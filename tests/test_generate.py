"""Option generation (dbox/agents/generate.py) and `dbox think`.

No test here may reach a real model: the agent executable always comes from
config (`claude.cli`), pointed either at `tests/fixtures/fake_claude*.sh`
(fixed JSON on stdout) or at a deliberately broken stand-in (`/bin/echo`,
`/usr/bin/false`) to exercise the failure paths.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from dbox import cli, config as config_mod, db as db_mod
from dbox.agents import execute as execute_mod
from dbox.agents import generate
from dbox.agents import options as options_mod
from dbox.agents.pool import PoolManager
from dbox.models import Item
from dbox.store import Store
from dbox.tui import anim, keys
from dbox.tui import app as app_mod
from dbox.tui.layout import display_width

FIXTURES = Path(__file__).parent / "fixtures"
FAKE_CLAUDE = str(FIXTURES / "fake_claude.sh")
FAKE_CLAUDE_DEGENERATE = str(FIXTURES / "fake_claude_degenerate.sh")


def _config(cli_path: str = FAKE_CLAUDE, *, models: list[str] | None = None) -> dict:
    return {
        "claude": {"cli": cli_path},
        "models": {"claude": {"order": ["fake-model"] if models is None else models},
                   "gpt": {"order": []}, "cross_pool_fallback": False},
        "agent": {"pool": "claude", "timeout": 30},
    }


def _item(**over) -> dict:
    raw = {
        "id": "D01", "title": "等对方选方案", "kind": "决定", "priority": "P1", "status": "todo",
        "who": "小明", "due": None, "next": "等对方回方案", "context": "两个方案没定",
        "links": [], "history": [{"at": "2026-12-01 09:00", "by": "cli", "note": "新建"}],
        "watch": [{"type": "lark_thread", "thread": "om_fake", "label": "Lark 话题 · 方案讨论"}],
        "watch_state": {"lark_thread:om_fake": {
            "label": "Lark 话题 · 方案讨论", "fp": "fp-1", "summary": "对方给了两个方案",
            "recent": [{"time": "2026-12-01 18:20", "who": "小明", "text": "方案 A 还是 B？", "mine": False}],
        }},
    }
    raw.update(over)
    return raw


@pytest.fixture()
def conn(tmp_path: Path):
    connection = db_mod.connect(tmp_path)
    yield connection
    connection.close()


def _rows(connection) -> list:
    return connection.execute("SELECT * FROM generations ORDER BY id").fetchall()


# ---- situation fingerprint ----


def test_basis_is_stable_for_an_unchanged_item() -> None:
    assert generate.basis(_item()) == generate.basis(_item())


@pytest.mark.parametrize("change", [
    {"priority": "P0"},
    {"due": "2026-12-05"},
    {"next": "我来定"},
    {"history": [{"at": "2026-12-01 09:00", "by": "cli", "note": "新建"},
                 {"at": "2026-12-02 09:00", "by": "kan", "note": "我看过了"}]},
    {"watch_state": {"lark_thread:om_fake": {"label": "x", "fp": "fp-2"}}},
])
def test_basis_changes_when_the_situation_changes(change: dict) -> None:
    assert generate.basis(_item(**change)) != generate.basis(_item())


def test_agent_written_next_does_not_change_the_basis(conn, tmp_path: Path) -> None:
    """Otherwise the agent's own output looks like new activity and
    re-triggers generation forever — one model call per round, on an item
    nothing new happened to.

    Driven through `execute.py`, which is the only thing that writes
    `next_by`: faking the field here would assert nothing about production.
    """
    before = _item(next="")
    store = Store(tmp_path)
    store.save({"version": 1, "items": [before], "last_refresh": None})
    generate.generate(conn, before, data_dir=tmp_path, config=_config())
    assert generate.needs_options(conn, before) is False

    result = execute_mod.execute_option(
        store, "D01",
        {"title": "定下一步", "actions": [{"type": "next", "text": "先核实两个方案的口径"}]},
        policy="balanced",
    )
    assert result["decision"] == "auto"

    after = store.load(force=True)["items"][0]
    assert after["next"] == "先核实两个方案的口径"
    assert after["next_by"] == execute_mod.ACTOR_AGENT
    assert generate.basis(after) == generate.basis(before)
    assert generate.needs_options(conn, after) is False


def test_a_next_the_user_picked_does_change_the_basis(conn, tmp_path: Path) -> None:
    """The mirror case: confirming an option is the user's own decision, so
    the item's situation really has moved and fresh options are warranted."""
    before = _item(next="")
    store = Store(tmp_path)
    store.save({"version": 1, "items": [before], "last_refresh": None})
    generate.generate(conn, before, data_dir=tmp_path, config=_config())

    execute_mod.run_option_actions(
        store, "D01",
        {"title": "定下一步", "actions": [{"type": "next", "text": "按方案 A 推进"}]},
        actor=execute_mod.ACTOR_USER,
    )

    after = store.load(force=True)["items"][0]
    assert after["next_by"] == execute_mod.ACTOR_USER
    assert generate.basis(after) != generate.basis(before)
    assert generate.needs_options(conn, after) is True


def test_agent_history_entries_do_not_change_the_basis() -> None:
    before = _item()
    after = _item(history=before["history"] + [{"at": "2026-12-02 10:00", "by": "agent", "note": "agent 已做：…"}])
    assert generate.basis(after) == generate.basis(before)


def test_reply_target_reads_the_watch_list() -> None:
    assert generate.reply_target(_item()) == (True, "Lark 话题 · 方案讨论")
    assert generate.reply_target(_item(watch=[{"type": "jira", "key": "ABC-1"}])) == (False, "")


# ---- parsing the agent's output ----


def test_parse_output_reads_the_cli_json_envelope() -> None:
    result, error = generate.parse_output(json.dumps(
        {"is_error": False, "total_cost_usd": 0.5, "structured_output": {"options": [{"label": "a"}]}}))
    assert error is None
    assert result["options"] == [{"label": "a"}]
    assert result["_cost"] == 0.5


def test_parse_output_accepts_a_bare_options_array() -> None:
    result, error = generate.parse_output('[{"label": "a"}]')
    assert error is None
    assert result == {"options": [{"label": "a"}]}


def test_parse_output_accepts_an_envelope_whose_result_string_is_the_json() -> None:
    result, error = generate.parse_output(json.dumps(
        {"result": json.dumps({"options": [{"label": "a"}]}), "total_cost_usd": 0.25}))
    assert error is None
    assert result["options"] == [{"label": "a"}]
    assert result["_cost"] == 0.25


def test_parse_output_skips_a_log_line_before_the_json() -> None:
    result, error = generate.parse_output('warning: cache miss\n{"options": [{"label": "a"}]}')
    assert error is None
    assert result["options"] == [{"label": "a"}]


def test_parse_output_reports_the_agents_own_error() -> None:
    result, error = generate.parse_output(json.dumps({"is_error": True, "result": "额度用完了"}))
    assert result is None
    assert "额度用完了" in error


@pytest.mark.parametrize("stdout", ["", "   ", "not json at all"])
def test_parse_output_rejects_non_json(stdout: str) -> None:
    result, error = generate.parse_output(stdout)
    assert result is None
    assert error


def test_parse_output_rejects_an_envelope_without_options() -> None:
    result, error = generate.parse_output(json.dumps({"result": "我不知道该怎么做"}))
    assert result is None
    assert "options" in error


# ---- validation ----


def test_validate_drops_a_reply_when_there_is_nowhere_to_reply() -> None:
    raw = {"options": [{"label": "回复对方", "actions": [{"type": "reply", "text": "好"}]}]}
    assert generate.validate(raw, can_reply=False) is None
    kept = generate.validate(raw, can_reply=True)
    assert kept["options"][0]["actions"] == [{"type": "reply", "text": "好", "to": ""}]


@pytest.mark.parametrize("action", [
    {"type": "status", "to": "finished"},      # not a Status value
    {"type": "priority", "to": "P9"},
    {"type": "due", "text": "下周一"},          # not YYYY-MM-DD
    {"type": "note", "text": ""},
    {"type": "next"},
    {"type": "snooze", "text": ""},
    {"type": "run", "text": ""},
    {"type": "shell", "text": "rm -rf /"},     # not an allowed action type at all
    "not even a dict",
])
def test_validate_drops_the_option_when_its_only_action_is_invalid(action) -> None:
    raw = {"options": [{"label": "做点什么", "actions": [action]}]}
    assert generate.validate(raw, can_reply=True) is None


def test_validate_keeps_the_valid_actions_of_a_mixed_option() -> None:
    raw = {"options": [{"label": "核实后再定", "actions": [
        {"type": "next", "text": "找数据同事核对"},
        {"type": "nonsense", "text": "不存在的动作"},
    ]}]}
    kept = generate.validate(raw, can_reply=True)
    assert [a["type"] for a in kept["options"][0]["actions"]] == ["next"]


def test_validate_looks_at_no_more_than_five_candidates() -> None:
    raw = {"options": [{"label": f"选项{i}", "actions": [{"type": "status", "to": "done"}]} for i in range(9)]}
    kept = generate.validate(raw, can_reply=False)
    assert len(kept["options"]) == generate.MAX_CANDIDATES


def test_validate_truncates_summary_and_situation() -> None:
    raw = {"summary": "长" * 900, "situation": "长" * 900,
           "options": [{"label": "关掉", "actions": [{"type": "status", "to": "archived"}]}]}
    kept = generate.validate(raw, can_reply=False)
    assert len(kept["summary"]) == generate.SUMMARY_LIMIT
    assert len(kept["situation"]) == generate.SITUATION_LIMIT


def test_validate_rejects_a_result_without_an_options_list() -> None:
    assert generate.validate({"summary": "…"}, can_reply=True) is None
    assert generate.validate("not a dict", can_reply=True) is None


def test_is_degenerate_flags_placeholder_content() -> None:
    assert generate.is_degenerate({"summary": "test", "situation": "TBD",
                                   "options": [{"label": "test"}]}) is True
    assert generate.is_degenerate({"summary": "对方已给方案，等你拍板", "situation": "等你选一个",
                                   "options": [{"label": "回复确认并标记完成"}]}) is False


def test_is_degenerate_allows_a_missing_summary() -> None:
    """`summary`/`situation` are optional in the schema — absent is not the
    same as nonsense, and must not cost a usable option set."""
    assert generate.is_degenerate({"options": [{"label": "回复确认并标记完成"}]}) is False


# ---- generate() ----


def test_generate_writes_validated_normalized_options(conn, tmp_path: Path) -> None:
    result = generate.generate(conn, _item(), data_dir=tmp_path, config=_config())
    assert result["status"] == "ok", result
    assert result["model"] == "fake-model"
    assert result["situation"] == "等你在两个方案里选一个"

    options = result["options"]
    # The fixture offers 4; one is dropped as unexecutable (a `due` that
    # isn't a date), leaving 3 — which is also the cap.
    assert len(options) == 3
    assert options[0]["recommended"] is True
    assert all(not o["recommended"] for o in options[1:])
    assert all(display_width(o["title"]) <= 24 for o in options)
    assert options[0]["detail"].startswith("按对方给的方案直接回复确认")  # untruncated title kept
    assert options[0]["confidence"] == 0.82
    assert [a["type"] for a in options[1]["actions"]] == ["next"]  # unknown action type dropped

    rows = _rows(conn)
    assert len(rows) == 1
    assert rows[0]["item_id"] == "D01"
    assert rows[0]["basis_hash"] == generate.basis_hash(generate.basis(_item()))
    assert rows[0]["kind"] == generate.KIND
    assert rows[0]["cost_usd"] == pytest.approx(0.0123)
    assert json.loads(rows[0]["options_json"]) == options


def test_generate_does_not_touch_the_items_file(conn, tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.save({"version": 1, "items": [_item()], "last_refresh": None})
    before = store.data_file.read_text(encoding="utf-8")
    generate.generate(conn, _item(), data_dir=tmp_path, config=_config())
    assert store.data_file.read_text(encoding="utf-8") == before


def test_second_generate_for_the_same_situation_is_served_from_cache(conn, tmp_path: Path) -> None:
    first = generate.generate(conn, _item(), data_dir=tmp_path, config=_config())
    # A broken executable now: a cache hit must not shell out at all.
    second = generate.generate(conn, _item(), data_dir=tmp_path, config=_config("/usr/bin/false"))
    assert second["status"] == "cached"
    assert second["gid"] == first["gid"]
    assert second["options"] == first["options"]
    assert len(_rows(conn)) == 1


def test_a_changed_situation_generates_again(conn, tmp_path: Path) -> None:
    generate.generate(conn, _item(), data_dir=tmp_path, config=_config())
    result = generate.generate(conn, _item(priority="P0"), data_dir=tmp_path, config=_config())
    assert result["status"] == "ok"
    assert len(_rows(conn)) == 2


def test_force_regenerates_despite_the_cache(conn, tmp_path: Path) -> None:
    generate.generate(conn, _item(), data_dir=tmp_path, config=_config())
    result = generate.generate(conn, _item(), data_dir=tmp_path, config=_config(), force=True)
    assert result["status"] == "ok"
    assert len(_rows(conn)) == 2


def test_generate_with_no_configured_model_never_spawns_anything(conn, tmp_path: Path) -> None:
    result = generate.generate(conn, _item(), data_dir=tmp_path, config=_config("/nonexistent", models=[]))
    assert result["status"] == "pool_exhausted"
    assert result["options"] == []
    assert _rows(conn) == []


def test_generate_reports_a_failing_agent(conn, tmp_path: Path) -> None:
    result = generate.generate(conn, _item(), data_dir=tmp_path, config=_config("/usr/bin/false"))
    assert result["status"] == "error"
    assert "退出码" in result["error"]
    assert _rows(conn) == []


def test_generate_reports_unparseable_output(conn, tmp_path: Path) -> None:
    result = generate.generate(conn, _item(), data_dir=tmp_path, config=_config("/bin/echo"))
    assert result["status"] == "error"
    assert _rows(conn) == []


def test_generate_discards_placeholder_output(conn, tmp_path: Path) -> None:
    result = generate.generate(conn, _item(), data_dir=tmp_path, config=_config(FAKE_CLAUDE_DEGENERATE))
    assert result["status"] == "error"
    assert "占位" in result["error"]
    assert _rows(conn) == []


def test_generate_drops_a_reply_option_on_an_item_with_no_reply_channel(conn, tmp_path: Path) -> None:
    """Same fixture output, item with only a Jira watch: the reply option is
    unexecutable there, so it must not reach the stored option set."""
    item = _item(watch=[{"type": "jira", "key": "ABC-1"}])
    result = generate.generate(conn, item, data_dir=tmp_path, config=_config())
    assert result["status"] == "ok"
    types = [a["type"] for option in result["options"] for a in option["actions"]]
    assert "reply" not in types


def test_generate_logs_the_run(conn, tmp_path: Path) -> None:
    generate.generate(conn, _item(), data_dir=tmp_path, config=_config())
    logs = list((tmp_path / "runs").glob("think-D01-*.jsonl"))
    assert len(logs) == 1
    events = [json.loads(line)["event"] for line in logs[0].read_text(encoding="utf-8").splitlines()]
    assert events == ["started", "finished"]


# ---- latest() / latest_options() ----


def test_latest_is_none_before_any_generation(conn) -> None:
    assert generate.latest(conn, "D01") is None


def test_latest_returns_the_newest_generation_id_for_push_dedup(conn, tmp_path: Path) -> None:
    """`gid` is what `dbox/lark/push.py` dedupes pushed cards on, so it has to
    be the row id of the generation the options actually came from — a newer
    generation means a new card is worth sending."""
    first = generate.generate(conn, _item(), data_dir=tmp_path, config=_config())
    found = generate.latest(conn, "D01")
    assert found is not None
    assert found["options"] == first["options"]
    gid = found["gid"]

    newest = generate.generate(conn, _item(priority="P0"), data_dir=tmp_path, config=_config())
    again = generate.latest(conn, "D01")
    assert again is not None and again["gid"] > gid
    assert again["options"] == newest["options"]
    assert again["summary"] == newest["summary"]


def test_latest_options_is_empty_before_any_generation(conn) -> None:
    assert generate.latest_options(conn, "D01") == []


def test_latest_options_returns_the_newest_generation(conn, tmp_path: Path) -> None:
    generate.generate(conn, _item(), data_dir=tmp_path, config=_config())
    newest = generate.generate(conn, _item(priority="P0"), data_dir=tmp_path, config=_config())
    assert generate.latest_options(conn, "D01") == newest["options"]


def test_latest_skips_consumed_generations(conn) -> None:
    """Once one of a generation's options was carried out (a reply you already
    sent), it must not come back as "pick an action"."""
    for gid_label, consumed in (("回复确认", 0), ("回复 Dave：已查到原因", 1)):
        conn.execute(
            "INSERT INTO generations (item_id, basis_hash, kind, options_json, created_at, consumed) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("D01", "x", generate.KIND, json.dumps([{"label": gid_label}]), "2026-12-01 10:00", consumed),
        )
    conn.commit()
    assert [o["title"] for o in generate.latest_options(conn, "D01")] == ["回复确认"]
    conn.execute("UPDATE generations SET consumed=1")
    conn.commit()
    assert generate.latest(conn, "D01") is None


def test_latest_options_normalizes_a_row_of_raw_options(conn) -> None:
    """A row written in the raw `label`/`actions` shape (a legacy agent.db, a
    hand-written row) still comes back in the normalized shape callers render."""
    conn.execute(
        "INSERT INTO generations (item_id, basis_hash, kind, options_json, created_at) VALUES (?, ?, ?, ?, ?)",
        ("D01", "x", generate.KIND, json.dumps([{"label": "回复确认", "why": "闭环"}]), "2026-12-01 10:00"),
    )
    conn.commit()
    options = generate.latest_options(conn, "D01")
    assert options[0]["title"] == "回复确认"
    assert options[0]["recommended"] is True


def test_latest_options_tolerates_a_corrupt_row(conn) -> None:
    conn.execute(
        "INSERT INTO generations (item_id, basis_hash, kind, options_json, created_at) VALUES (?, ?, ?, ?, ?)",
        ("D01", "x", generate.KIND, "{not json", "2026-12-01 10:00"),
    )
    conn.commit()
    assert generate.latest_options(conn, "D01") == []


# ---- which items need options ----


def test_needs_options_skips_finished_items(conn) -> None:
    assert generate.needs_options(conn, _item(status="done")) is False
    assert generate.needs_options(conn, _item(status="archived")) is False


def test_needs_options_skips_an_item_waiting_on_someone_else(conn) -> None:
    assert generate.needs_options(conn, _item(status="waiting")) is False
    assert generate.needs_options(conn, _item(status="waiting", unread=True)) is True


def test_needs_options_is_false_once_this_situation_has_options(conn, tmp_path: Path) -> None:
    assert generate.needs_options(conn, _item()) is True
    generate.generate(conn, _item(), data_dir=tmp_path, config=_config())
    assert generate.needs_options(conn, _item()) is False
    assert generate.needs_options(conn, _item(), ignore_cache=True) is True


def test_pending_items_orders_by_priority_then_due(conn) -> None:
    items = [
        _item(id="D03", priority="P2"),
        _item(id="D01", priority="P0", due="2026-12-09"),
        _item(id="D02", priority="P1"),
        _item(id="D04", priority="P0", due="2026-12-03"),
        _item(id="D05", status="done"),
    ]
    assert [raw["id"] for raw in generate.pending_items(conn, items)] == ["D04", "D01", "D02", "D03"]
    assert [raw["id"] for raw in generate.pending_items(conn, items, limit=2)] == ["D04", "D01"]


def test_generate_all_processes_up_to_the_limit(conn, tmp_path: Path) -> None:
    items = [_item(id="D01"), _item(id="D02"), _item(id="D03")]
    results = generate.generate_all(conn, items, data_dir=tmp_path, config=_config(), limit=2)
    assert [r["item_id"] for r in results] == ["D01", "D02"]
    assert all(r["status"] == "ok" for r in results)
    assert len(_rows(conn)) == 2


def test_generate_all_stops_when_the_pool_is_exhausted(conn, tmp_path: Path) -> None:
    """One `pool_exhausted` means every model is cooling down, so the rest of
    the batch would only collect the same failure."""
    items = [_item(id="D01"), _item(id="D02"), _item(id="D03")]
    pool = PoolManager(_config())
    pool.mark_cooldown("claude", "fake-model")
    results = generate.generate_all(conn, items, data_dir=tmp_path, config=_config(), pool_manager=pool)
    assert [r["status"] for r in results] == ["pool_exhausted"]


# ---- `dbox think` ----


@pytest.fixture()
def think_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`dbox think` with a config file that points `claude.cli` at the
    fixture, and a data dir holding one item."""
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        f'[claude]\ncli = "{FAKE_CLAUDE}"\n[models.claude]\norder = ["fake-model"]\n'
        '[agent]\ntimeout = 30\n', encoding="utf-8")
    monkeypatch.setattr(config_mod.paths, "config_file", lambda: config_path)
    data_dir = tmp_path / "data"
    Store(data_dir).save({"version": 1, "items": [_item()], "last_refresh": None})
    return data_dir


def test_think_one_item_prints_the_options_it_generated(think_cli: Path, capsys) -> None:
    rc = cli.main(["--data", str(think_cli), "think", "d01"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "D01 生成了 3 个选项（模型 fake-model）" in out
    assert "❯ 1" in out
    connection = db_mod.connect(think_cli)
    try:
        assert len(_rows(connection)) == 1
    finally:
        connection.close()


def test_think_again_reports_the_cached_options(think_cli: Path, capsys) -> None:
    cli.main(["--data", str(think_cli), "think", "D01"])
    capsys.readouterr()
    rc = cli.main(["--data", str(think_cli), "think", "D01"])
    assert rc == 0
    assert "沿用上次的 3 个选项" in capsys.readouterr().out


def test_think_unknown_item_exits_1(think_cli: Path, capsys) -> None:
    assert cli.main(["--data", str(think_cli), "think", "D99"]) == 1
    assert "D99" in capsys.readouterr().out


def test_think_without_an_id_or_all_exits_1(think_cli: Path, capsys) -> None:
    assert cli.main(["--data", str(think_cli), "think"]) == 1
    assert "--all" in capsys.readouterr().out


def test_think_all_generates_for_pending_items(think_cli: Path, capsys) -> None:
    rc = cli.main(["--data", str(think_cli), "think", "--all", "--limit", "5"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "D01 生成了 3 个选项" in out
    assert "完成 1 项，失败 0 项" in out


def test_think_all_with_nothing_pending_says_so(think_cli: Path, capsys) -> None:
    cli.main(["--data", str(think_cli), "think", "--all"])
    capsys.readouterr()
    rc = cli.main(["--data", str(think_cli), "think", "--all"])
    assert rc == 0
    assert "没有需要生成选项的事项" in capsys.readouterr().out


def test_think_exits_1_when_the_agent_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text('[claude]\ncli = "/usr/bin/false"\n[models.claude]\norder = ["fake-model"]\n',
                           encoding="utf-8")
    monkeypatch.setattr(config_mod.paths, "config_file", lambda: config_path)
    data_dir = tmp_path / "data"
    Store(data_dir).save({"version": 1, "items": [_item()], "last_refresh": None})
    assert cli.main(["--data", str(data_dir), "think", "D01"]) == 1
    assert "生成失败" in capsys.readouterr().out


# ---- TUI wiring (the `g` key and the decision panel) ----


class _RecordingWin:
    """Window stand-in that keeps every string drawn into it, for asserting on
    panel content without a real curses screen."""

    def __init__(self, height: int = 20, width: int = 60) -> None:
        self.h, self.w = height, width
        self.drawn: list[str] = []

    def getmaxyx(self):
        return (self.h, self.w)

    def erase(self):
        self.drawn = []

    def addstr(self, y, x, s, attr=0):
        self.drawn.append(s)

    def text(self) -> str:
        return "\n".join(self.drawn)


def _vm(**over) -> app_mod.RowVM:
    options = over.pop("options", [])
    item = Item.from_dict(_item(**over))
    return app_mod.RowVM(item=item, tag="", tag_label="", age="1h", source="Lark 话题", options=options)


def test_options_for_prefers_generated_options_over_the_next_placeholder() -> None:
    generated = [{"title": "回复确认并关掉", "detail": "", "why": "闭环",
                  "confidence": 0.8, "recommended": True, "actions": [{"type": "status", "to": "done"}]}]
    assert app_mod.options_for(_vm(options=generated)) == generated


def test_options_for_falls_back_to_next_only_without_a_generation() -> None:
    assert app_mod.options_for(_vm(next="等对方回方案"))[0]["title"] == "等对方回方案"
    assert app_mod.options_for(_vm(next=""))[0]["title"] == "自己输入决策"


def test_build_rows_snapshots_the_generated_options(conn, tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.save({"version": 1, "items": [_item()], "last_refresh": None})
    assert app_mod.build_rows(store, conn)[0].options == []

    result = generate.generate(conn, _item(), data_dir=tmp_path, config=_config())
    store.load(force=True)
    assert app_mod.build_rows(store, conn)[0].options == result["options"]


def test_decision_panel_shows_the_loading_line_while_generating() -> None:
    win = _RecordingWin()
    app_mod.draw_decision(win, _vm(next="等对方回方案"), 0, 0.0, generating=True)
    text = win.text()
    assert "正在生成选项" in text
    # The options it is about to replace are not offered in the meantime.
    assert "等对方回方案" not in text


def test_decision_panel_lists_the_options_when_not_generating() -> None:
    win = _RecordingWin()
    app_mod.draw_decision(win, _vm(next="等对方回方案"), 0, 0.0)
    assert "等对方回方案" in win.text()


def test_decision_panel_previews_what_the_selected_option_would_do() -> None:
    """design-v5.md:65 「选中项下方预览将要执行的内容（例如将发出的回复稿）」—
    the draft itself, not the option title echoed back."""
    generated = options_mod.normalize([{
        "label": "回复确认走这个方案，并标记完成", "why": "没有待确认项", "confidence": 0.8,
        "actions": [{"type": "reply", "text": "就按这个方案来。"}, {"type": "status", "to": "done"}],
    }])
    win = _RecordingWin()
    app_mod.draw_decision(win, _vm(options=generated), 0, 0.0)
    text = win.text()
    # 12-02 起逐个动作分行：回复是标题行 + 正文，状态是一行
    assert "将执行" in text
    assert "回复\n" in text and "就按这个方案来" in text
    assert "状态改为 done" in text


def test_decision_panel_preview_falls_back_to_the_title_without_actions() -> None:
    win = _RecordingWin()
    app_mod.draw_decision(win, _vm(next="等对方回方案"), 0, 0.0)
    assert "没有可执行的动作" in win.text()


def test_g_is_bound_to_generate_options_in_the_list_and_decision_panels() -> None:
    assert keys.handler_for("list", "g") == "generate_options"
    assert keys.handler_for("decision", "g") == "generate_options"
    assert any(k.keys == "g" and k.handler == "generate_options" for k in keys.KEYS)


def test_loop_timeout_keeps_ticking_for_a_worker_even_without_animation(monkeypatch) -> None:
    monkeypatch.setenv("DBOX_NO_ANIM", "1")
    assert app_mod.loop_timeout() == -1
    assert app_mod.loop_timeout(busy=True) == anim.PERIOD_MS


def _app(tmp_path: Path, monkeypatch, config: dict) -> app_mod.App:
    monkeypatch.setenv("NO_COLOR", "1")  # no initscr() here, so skip color setup
    store = Store(tmp_path)
    store.save({"version": 1, "items": [_item()], "last_refresh": None})
    return app_mod.App(store, db_mod.connect(tmp_path), config)


def _wait_until(predicate, timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_g_generates_in_the_background_and_the_panel_picks_it_up(tmp_path: Path, monkeypatch) -> None:
    app = _app(tmp_path, monkeypatch, _config())
    try:
        assert app.current().options == []
        app.generate_options()
        assert app.mode == "decision"
        assert _wait_until(lambda: not app.generating), "生成线程没有结束"

        assert app.poll_background() is True
        options = app.current().options
        assert len(options) == 3
        assert options[0]["recommended"] is True
        assert "3 个选项" in app.message
        assert app.poll_background() is False  # nothing left to pick up
    finally:
        app.conn.close()


def test_g_while_a_generation_is_in_flight_does_not_start_a_second_one(tmp_path: Path, monkeypatch) -> None:
    release = threading.Event()
    calls: list[str] = []

    def fake_generate(conn, raw_item, **kwargs):
        calls.append(raw_item["id"])
        release.wait(20)
        return {"item_id": raw_item["id"], "status": "ok", "options": [], "summary": "",
                "situation": "", "gid": 1, "model": "fake-model", "error": None}

    monkeypatch.setattr(app_mod.generate_mod, "generate", fake_generate)
    app = _app(tmp_path, monkeypatch, _config())
    try:
        app.generate_options()
        assert _wait_until(lambda: calls == ["D01"]), "生成线程没有启动"
        assert app.generating == {"D01"}

        app.generate_options()  # the second `g` while the first is still running
        assert "正在生成选项" in app.message
        release.set()
        assert _wait_until(lambda: not app.generating)
        assert calls == ["D01"]
    finally:
        release.set()
        app.conn.close()


def test_a_failing_generation_surfaces_as_a_message_not_a_crash(tmp_path: Path, monkeypatch) -> None:
    app = _app(tmp_path, monkeypatch, _config("/usr/bin/false"))
    try:
        app.generate_options()
        assert _wait_until(lambda: not app.generating)
        app.poll_background()
        assert "生成失败" in app.message
        assert app.current().options == []
    finally:
        app.conn.close()

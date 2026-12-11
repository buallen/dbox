"""CLI subcommand tests: add/list/run/lark/doctor and the engine pass-throughs.

Nothing here may start a real model call or reach Lark: runs are launched
through a patched `agent.launch_run`, and every push test is a dry run or
has `send_card` patched.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from dbox import cli, config as config_mod, db as db_mod
from dbox.store import Store


@pytest.fixture(autouse=True)
def _isolated_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test gets its own (nonexistent) config file, so `config.load()`
    inside the CLI functions resolves to clean defaults rather than
    whatever `~/.config/dbox/config.toml` happens to contain on this
    machine."""
    monkeypatch.setattr(config_mod.paths, "config_file", lambda: tmp_path / "unused-config.toml")


def _store_with(tmp_path: Path, items: list[dict]) -> Store:
    store = Store(tmp_path)
    store.save({"version": 1, "items": items, "last_refresh": None})
    return store


def _run_cli(argv: list[str]) -> int:
    return cli.main(argv)


def test_add_creates_item_with_sequential_id(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [{"id": "D01", "title": "existing", "status": "todo"}])
    rc = _run_cli(["--data", str(tmp_path), "add", "新事项", "--who", "小明", "--next", "跟进一下"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "D02" in out

    items = Store(tmp_path).load(force=True)["items"]
    added = items[-1]
    assert added["id"] == "D02"
    assert added["title"] == "新事项"
    assert added["who"] == "小明"
    assert added["status"] == "todo"
    assert added["history"][0]["note"] == "新建"


def test_add_wait_flag_sets_waiting_status(tmp_path: Path) -> None:
    _run_cli(["--data", str(tmp_path), "add", "等对方", "--wait"])
    items = Store(tmp_path).load(force=True)["items"]
    assert items[0]["status"] == "waiting"


def test_add_due_short_form_gets_current_year(tmp_path: Path) -> None:
    _run_cli(["--data", str(tmp_path), "add", "有截止日", "--due", "12-25"])
    items = Store(tmp_path).load(force=True)["items"]
    assert items[0]["due"].endswith("-12-25")
    assert len(items[0]["due"]) == len("YYYY-12-25")


def test_add_jira_and_pr_attach_watches(tmp_path: Path) -> None:
    _run_cli(["--data", str(tmp_path), "add", "带关联", "--jira", "CB-123", "--pr", "example/repo#45"])
    item = Store(tmp_path).load(force=True)["items"][0]
    types = {w["type"] for w in item["watch"]}
    assert types == {"jira", "gh_pr"}
    pr_watch = next(w for w in item["watch"] if w["type"] == "gh_pr")
    assert pr_watch["repo"] == "example/repo"
    assert pr_watch["number"] == 45


def test_add_rejects_bad_priority(tmp_path: Path, capsys) -> None:
    rc = _run_cli(["--data", str(tmp_path), "add", "坏优先级", "--priority", "P9"])
    assert rc == 1
    assert not Store(tmp_path).load(force=True)["items"]


def test_add_rejects_bad_pr_format(tmp_path: Path) -> None:
    rc = _run_cli(["--data", str(tmp_path), "add", "坏PR", "--pr", "not-a-valid-pr"])
    assert rc == 1
    assert not Store(tmp_path).load(force=True)["items"]


def test_add_rejects_pr_missing_owner_slash(tmp_path: Path) -> None:
    rc = _run_cli(["--data", str(tmp_path), "add", "缺owner", "--pr", "repo#123"])
    assert rc == 1
    assert not Store(tmp_path).load(force=True)["items"]


def test_list_json_defaults_to_all_statuses(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [
        {"id": "D01", "title": "a", "status": "todo"},
        {"id": "D02", "title": "b", "status": "done"},
        {"id": "D03", "title": "c", "status": "archived"},
    ])
    rc = _run_cli(["--data", str(tmp_path), "list", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert len(out) == 3


def test_list_status_filter(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [
        {"id": "D01", "title": "a", "status": "todo"},
        {"id": "D02", "title": "b", "status": "done"},
    ])
    rc = _run_cli(["--data", str(tmp_path), "list", "--json", "--status", "todo"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert [it["id"] for it in out] == ["D01"]


def test_list_status_all_is_equivalent_to_no_filter(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [
        {"id": "D01", "title": "a", "status": "todo"},
        {"id": "D02", "title": "b", "status": "done"},
    ])
    rc = _run_cli(["--data", str(tmp_path), "list", "--json", "--status", "all"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert len(out) == 2


def test_list_bad_status_fails_with_hint(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [{"id": "D01", "title": "a", "status": "todo"}])
    rc = _run_cli(["--data", str(tmp_path), "list", "--json", "--status", "nonsense"])
    assert rc == 1
    assert "nonsense" in capsys.readouterr().out


def test_list_search_matches_title_case_insensitively(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [
        {"id": "D01", "title": "核对发布清单", "status": "todo"},
        {"id": "D02", "title": "回复客户工单", "status": "todo"},
    ])
    rc = _run_cli(["--data", str(tmp_path), "list", "--json", "--search", "客户"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert [it["id"] for it in out] == ["D02"]


def test_list_human_output_when_no_items(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [])
    rc = _run_cli(["--data", str(tmp_path), "list"])
    assert rc == 0
    assert capsys.readouterr().out.strip() != ""


def test_run_without_instruction_says_what_to_write(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [{"id": "D01", "title": "跟进一下", "status": "todo", "next": "核实一下"}])
    assert _run_cli(["--data", str(tmp_path), "run", "D01"]) == 2
    assert "dbox run" in capsys.readouterr().out


def test_run_unknown_item_fails(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [])
    rc = _run_cli(["--data", str(tmp_path), "run", "D99", "看一下"])
    assert rc == 1
    captured = capsys.readouterr()
    assert "D99" in captured.out + captured.err


def test_run_records_the_run_and_launches_it_in_the_background(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """`dbox run` takes the same path as choosing a 派 agent option: a runs row,
    a history note, and a detached process — never a model call in-process."""
    from dbox.engine import agent

    launched: list[int] = []
    monkeypatch.setattr(agent, "launch_run", lambda rid, dbox_path=None: launched.append(rid))
    _store_with(tmp_path, [{"id": "D01", "title": "跟进一下", "status": "todo", "priority": "P1", "next": "核实一下"}])
    rc = _run_cli(["--data", str(tmp_path), "run", "1", "核对", "线上配置"])
    assert rc == 0 and len(launched) == 1
    conn = db_mod.connect(tmp_path)
    row = conn.execute("SELECT * FROM runs WHERE id=?", (launched[0],)).fetchone()
    conn.close()
    assert row["item_id"] == "D01" and row["instruction"] == "核对 线上配置"
    notes = [h["note"] for h in Store(tmp_path).load(force=True)["items"][0]["history"]]
    assert any(f"run {launched[0]}" in n for n in notes)


def _card_text(card: dict) -> str:
    return json.dumps(card, ensure_ascii=False)


def test_lark_preview_links_jira_with_the_configured_base_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """`preview` builds the card with the same config `push` uses."""
    config_path = tmp_path / "config.toml"
    config_path.write_text('[jira]\nbase_url = "https://jira.example/"\n', encoding="utf-8")
    monkeypatch.setattr(config_mod.paths, "config_file", lambda: config_path)

    data_dir = tmp_path / "data"
    _store_with(data_dir, [{"id": "D01", "title": "核对发布清单", "status": "todo", "priority": "P1",
                            "watch": [{"type": "jira", "key": "ABC-1"}]}])
    rc = _run_cli(["--data", str(data_dir), "lark", "preview", "D01", "--json"])
    assert rc == 0
    assert "https://jira.example/browse/ABC-1" in _card_text(json.loads(capsys.readouterr().out))


def _capture_core(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    from dbox.engine import core

    calls: list[list[str]] = []
    monkeypatch.setattr(core, "main", lambda argv=None: calls.append(list(argv)))
    return calls


def test_autopilot_once_is_one_scheduler_round(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _capture_core(monkeypatch)
    _store_with(tmp_path, [])
    assert _run_cli(["--data", str(tmp_path), "autopilot"]) == 2        # --once is required
    assert _run_cli(["--data", str(tmp_path), "autopilot", "--once"]) == 0
    assert _run_cli(["--data", str(tmp_path), "autopilot", "--once", "--dry-run", "--limit", "3"]) == 0
    assert calls == [["autocron"], ["auto", "3", "--dry"]]


def test_engine_pass_through_commands_keep_their_flags(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _capture_core(monkeypatch)
    _store_with(tmp_path, [])
    _run_cli(["--data", str(tmp_path), "auto", "2", "--dry", "--full"])
    _run_cli(["--data", str(tmp_path), "refresh", "D01", "--dry-run"])
    _run_cli(["--data", str(tmp_path), "snooze", "D01", "2h", "等回复"])
    assert calls == [["auto", "2", "--dry", "--full"], ["refresh", "D01", "--dry-run"],
                     ["snooze", "D01", "2h", "等回复"]]


def test_engine_exit_message_is_a_line_not_a_traceback(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [])
    assert _run_cli(["--data", str(tmp_path), "show", "D42"]) == 1
    assert "D42" in capsys.readouterr().err


def _with_options(data_dir: Path, item_id: str = "D01") -> None:
    """Caches one option set for the item, the way pre-generation would."""
    from dbox.engine import agent, conf

    conf.configure(config_mod.load(), data_dir)
    it = Store(data_dir).load(force=True)["items"][0]
    agent.cache_put(item_id, agent.basis(it), {"summary": "要确认范围", "situation": "等产品回复",
                                               "options": [{"label": "催一下产品", "actions": []}]},
                    "suggest", None, now_ts="2026-12-01 10:00")


def test_lark_push_dry_run_lists_the_cards_and_sends_nothing(tmp_path: Path, capsys) -> None:
    """A dry run needs no credentials and no open_id — it is the way to see
    what a timer would send before configuring anything."""
    data_dir = tmp_path / "data"
    _store_with(data_dir, [{"id": "D01", "title": "核对发布清单", "status": "todo", "priority": "P1",
                            "next": "跟产品确认范围"}])
    _with_options(data_dir)
    rc = _run_cli(["--data", str(data_dir), "lark", "push", "--dry-run", "--limit", "3"])
    assert rc == 0
    assert "D01 会推送" in capsys.readouterr().out
    conn = db_mod.connect(data_dir)
    assert conn.execute("SELECT COUNT(*) AS n FROM lark_cards").fetchone()["n"] == 0
    conn.close()


@pytest.mark.parametrize("argv", [["lark", "push"], ["push"]])
def test_push_without_my_open_id_sends_nothing_and_says_what_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, argv: list[str]
) -> None:
    from dbox.engine import larkd

    sent: list = []
    monkeypatch.setattr(larkd, "send_card", lambda card: sent.append(card) or ("om_1", None))
    _store_with(tmp_path, [{"id": "D01", "title": "a", "status": "todo", "priority": "P1", "next": "b"}])
    _with_options(tmp_path)
    rc = _run_cli(["--data", str(tmp_path), *argv])
    captured = capsys.readouterr()
    assert rc == 2 and sent == []
    assert "请配置 [me] lark_open_id" in captured.out + captured.err


def _weekday_noon(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import datetime

    from dbox.engine import core

    monkeypatch.setattr(core, "now", lambda: datetime(2026, 12, 2, 12, 0, tzinfo=core.tz()))  # a Wednesday


def test_lark_push_holds_inside_quiet_hours_but_push_now_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text('[lark]\nquiet_from = "09:00"\nquiet_to = "18:00"\n', encoding="utf-8")
    monkeypatch.setattr(config_mod.paths, "config_file", lambda: config_path)
    _weekday_noon(monkeypatch)
    data_dir = tmp_path / "data"
    _store_with(data_dir, [{"id": "D01", "title": "核对发布清单", "status": "todo", "priority": "P1",
                            "next": "跟产品确认范围"}])
    _with_options(data_dir)
    assert _run_cli(["--data", str(data_dir), "lark", "push", "--dry-run"]) == 0
    assert "9:00–18:00 不推送" in capsys.readouterr().out
    assert _run_cli(["--data", str(data_dir), "push", "--dry-run"]) == 0
    assert "D01 会推送" in capsys.readouterr().out


def test_lark_push_rejects_a_malformed_quiet_hour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text('[lark]\nquiet_from = "十点"\nquiet_to = "08:00"\n', encoding="utf-8")
    monkeypatch.setattr(config_mod.paths, "config_file", lambda: config_path)
    _weekday_noon(monkeypatch)
    _store_with(tmp_path / "data", [{"id": "D01", "title": "a", "status": "todo", "next": "b"}])
    rc = _run_cli(["--data", str(tmp_path / "data"), "lark", "push", "--dry-run"])
    assert rc == 2
    assert "quiet_from" in capsys.readouterr().out


def test_lark_preview_png_writes_an_image(tmp_path: Path, capsys) -> None:
    pytest.importorskip("PIL", reason="Pillow is only needed to rasterize card illustrations")
    data_dir = tmp_path / "data"
    _store_with(data_dir, [{"id": "D01", "title": "核对发布清单", "status": "todo", "priority": "P1", "next": "跟产品确认范围"}])
    out = tmp_path / "shots" / "D01.png"
    rc = _run_cli(["--data", str(data_dir), "lark", "preview", "D01", "--png", str(out)])
    assert rc == 0
    assert out.exists() and out.stat().st_size > 0
    assert str(out) in capsys.readouterr().out


def test_lark_preview_png_for_unknown_item_writes_nothing(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [])
    out = tmp_path / "D99.png"
    assert _run_cli(["--data", str(tmp_path), "lark", "preview", "D99", "--png", str(out)]) == 1
    assert not out.exists()


def test_lark_status_reports_unconfigured_and_zero_pending(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [])
    rc = _run_cli(["--data", str(tmp_path), "lark", "status"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "0" in out


def test_lark_status_counts_open_pending(tmp_path: Path, capsys) -> None:
    _store_with(tmp_path, [{"id": "D01", "title": "a", "status": "todo"}])
    conn = db_mod.connect(tmp_path)
    conn.execute(
        "INSERT INTO lark_pending (item_id, card_mid, options_json, created_at, state) VALUES (?, ?, ?, ?, ?)",
        ("D01", "m1", "[]", 0, "open"),
    )
    conn.commit()
    conn.close()

    rc = _run_cli(["--data", str(tmp_path), "lark", "status"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "1" in out


def test_doctor_exit_code_never_above_one(tmp_path: Path) -> None:
    rc = _run_cli(["--data", str(tmp_path), "doctor"])
    assert rc in (0, 1)


def test_doctor_prints_a_line_per_check_with_a_mark(capsys, tmp_path: Path) -> None:
    rc = _run_cli(["--data", str(tmp_path), "doctor"])
    out = capsys.readouterr().out
    for name in ("python", "curses_wide_char", "agent (claude)", "models", "lark-cli", "gh", "font"):
        assert f"{name}:" in out
    assert rc in (0, 1)


def test_doctor_reports_fix_hint_for_missing_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text('[github]\ncli = "no-such-command-anywhere"\n', encoding="utf-8")
    monkeypatch.setattr(config_mod.paths, "config_file", lambda: config_path)

    _run_cli(["--data", str(tmp_path), "doctor"])
    out = capsys.readouterr().out
    gh_line = next(line for line in out.splitlines() if line.startswith("gh:"))
    assert "可选" in gh_line or "optional" in gh_line      # gh is optional: reported, never fails doctor
    assert "no-such-command-anywhere" in out


def test_doctor_bad_config_is_reported_but_does_not_crash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text("not_a_real_key = 1\n", encoding="utf-8")
    monkeypatch.setattr(config_mod.paths, "config_file", lambda: config_path)

    rc = _run_cli(["--data", str(tmp_path), "doctor"])
    assert rc == 1


# ---- subprocess smoke: every registered subcommand is really wired up ----
#
# The tests above call `cli.main()` in-process, which can't catch a subcommand
# that argparse accepts but `main()` never dispatches, nor one that dies on an
# uncaught exception on the way out (`dbox lark serve` printed a traceback when
# `lark-oapi` wasn't installed). So each subcommand also gets run as a real
# process here, and the roster is read back out of the parser so a newly added
# subcommand fails `test_every_registered_subcommand_has_a_smoke_case` until
# someone gives it one.

# name -> (argv after `--data <dir>`, acceptable exit codes). `None` means the
# subcommand is covered elsewhere (`tui` needs a terminal: tests/test_tui_pty.py).
SMOKE: dict[str, tuple[list[str], tuple[int, ...]] | None] = {
    "tui": None,
    "add": (["add", "冒烟事项", "--who", "Alice"], (0,)),
    "list": (["list", "--json"], (0,)),
    "refresh": (["refresh", "--dry-run"], (0,)),
    "cron": None,              # scheduler entry: same code as `refresh`, gated on the hour
    "autocron": None,          # scheduler entry: would start the bot round (covered by `auto --dry`)
    "auto": (["auto", "1", "--dry"], (0,)),
    # D99 doesn't exist, so these exercise the wiring without ever spawning a model.
    "run": (["run", "D99", "看一下"], (1,)),
    "exec-run": (["exec-run", "999"], (1,)),
    "think": (["think", "D99"], (1,)),
    "autopilot": (["autopilot", "--once", "--dry-run"], (0,)),
    "push": (["push", "--dry-run"], (0,)),
    "cost": (["cost"], (0,)),
    # #999 doesn't exist: one readable line and exit 1, not a traceback.
    "held": (["held", "999"], (1,)),
    "engine": (["engine", "nope"], (2,)),
    "ls": (["ls"], (0,)),
    "show": (["show", "D01"], (0,)),
    "done": (["done", "D99"], (1,)),
    "archive": (["archive", "D99"], (1,)),
    "wait": (["wait", "D99"], (1,)),
    "todo": (["todo", "D99"], (1,)),
    "snooze": (["snooze", "D99", "2h"], (1,)),
    "note": (["note", "D99", "x"], (1,)),
    "set": (["set", "D99", "priority", "P0"], (1,)),
    "open": (["open", "D99"], (1,)),
    "seen": (["seen", "D99"], (1,)),
    "doctor": (["doctor"], (0, 1)),
    # Isolated HOME/XDG (see _smoke_env): writes a throwaway config, or exits 2 with no agent on PATH.
    "init": (["init", "--json"], (0, 1, 2)),
    "lark preview": (["lark", "preview", "D01", "--json"], (0,)),
    "lark push": (["lark", "push", "--dry-run", "--limit", "2"], (0,)),
    "lark refresh": None,      # refresh + pre-generate + push: covered by its parts
    "lark status": (["lark", "status"], (0,)),
    # No DBox app configured: must say what's missing in one line, not crash.
    "lark whoami": (["lark", "whoami", "--email", "someone@example.com"], (1,)),
    # No lark-oapi / no app secret: has to be one readable line, not a traceback.
    "lark listen": (["lark", "listen"], (2,)),
    "lark serve": (["lark", "serve"], (2,)),
}


def _registered_subcommands() -> list[str]:
    """Every `name` / `parent child` the parser accepts, read off the parser
    itself rather than hand-listed."""
    names: list[str] = []

    def walk(parser: argparse.ArgumentParser, prefix: str = "") -> None:
        for action in parser._actions:
            if not isinstance(action, argparse._SubParsersAction):
                continue
            for name, child in action.choices.items():
                label = f"{prefix}{name}"
                if any(isinstance(a, argparse._SubParsersAction) for a in child._actions):
                    walk(child, f"{label} ")
                else:
                    names.append(label)

    walk(cli.build_parser())
    return names


def _smoke_data_dir(tmp_path: Path) -> Path:
    """One item, no watch points — `refresh` must not reach for lark-cli / gh /
    the network just because a smoke test ran."""
    data_dir = tmp_path / "data"
    _store_with(data_dir, [{"id": "D01", "title": "冒烟用事项", "status": "todo", "priority": "P1",
                            "who": "Alice", "next": "看一眼", "watch": [], "watch_state": {},
                            "history": []}])
    return data_dir


def _smoke_env(home: Path) -> dict[str, str]:
    """`$HOME` and both XDG roots inside the test's tmp dir, so a subprocess can
    neither read the developer's real config nor touch their real data dir.
    `lark.user_id` is set because `lark push --dry-run` needs to know who the
    cards would go to; no app_id/secret, so nothing can reach the network."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("DBOX_")}
    env.update({"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"), "DBOX_NO_INIT": "1",
                "XDG_DATA_HOME": str(home / ".local" / "share"),
                "LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8", "PYTHONIOENCODING": "utf-8"})
    config_dir = home / ".config" / "dbox"
    config_dir.mkdir(parents=True, exist_ok=True)
    # lark-cli / gh / claude point at `false`: a smoke run can never reach the network or a model
    (config_dir / "config.toml").write_text(
        '[lark]\nuser_id = "ou_example"\ncli = "false"\n[github]\ncli = "false"\n[claude]\ncli = "false"\n',
        encoding="utf-8")
    return env


def test_every_registered_subcommand_has_a_smoke_case() -> None:
    assert sorted(_registered_subcommands()) == sorted(SMOKE), (
        "argparse 里注册的子命令和 SMOKE 表不一致：新增子命令必须同时加一个冒烟用例")


@pytest.mark.parametrize("name", sorted(n for n, case in SMOKE.items() if case is not None))
def test_subcommand_smoke(name: str, tmp_path: Path) -> None:
    argv, codes = SMOKE[name]
    proc = subprocess.run(
        [sys.executable, "-m", "dbox", "--data", str(_smoke_data_dir(tmp_path)), *argv],
        cwd=str(Path(__file__).resolve().parent.parent), env=_smoke_env(tmp_path / "home"),
        capture_output=True, text=True, timeout=120,
    )
    output = proc.stdout + proc.stderr
    assert "Traceback" not in output, f"`dbox {name}` 甩了 traceback：\n{output[-1500:]}"
    assert "尚未实现" not in output, f"`dbox {name}` 注册了但 main() 没接上"
    assert proc.returncode in codes, f"`dbox {name}` 退出码 {proc.returncode}，期望 {codes}：\n{output[-1500:]}"


def test_lark_whoami_save_also_records_my_lark_cli_open_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """The bot app and lark-cli see me under different open_ids; `--save` writes
    both, so the engine can tell my own Lark messages apart from the other side's."""
    fake = tmp_path / "fake-lark-cli"
    fake.write_text('#!/bin/sh\n[ "$1 $2" = "auth status" ] || exit 3\n'
                    'echo \'{"identities":{"user":{"status":"ready","openId":"ou_cli_me"}},"identity":"user"}\'\n',
                    encoding="utf-8")
    fake.chmod(0o755)
    config_path = tmp_path / "config.toml"
    config_path.write_text(f'[lark]\ncli = "{fake}"\n', encoding="utf-8")
    monkeypatch.setattr(config_mod.paths, "config_file", lambda: config_path)
    from dbox.lark import client as lark_client
    monkeypatch.setattr(lark_client.LarkClient, "open_id_by_email", lambda self, email: ("ou_bot_me", None))
    _store_with(tmp_path / "data", [])
    rc = _run_cli(["--data", str(tmp_path / "data"), "lark", "whoami", "--email", "ada@example.com", "--save"])
    assert rc == 0
    import tomllib
    me = tomllib.loads(config_path.read_text(encoding="utf-8"))["me"]
    assert me["lark_open_id"] == "ou_bot_me"
    assert me["lark_cli_open_id"] == "ou_cli_me"


def test_lark_whoami_save_says_so_when_lark_cli_cannot_tell_who_i_am(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text('[lark]\ncli = "false"\n', encoding="utf-8")
    monkeypatch.setattr(config_mod.paths, "config_file", lambda: config_path)
    from dbox.lark import client as lark_client
    monkeypatch.setattr(lark_client.LarkClient, "open_id_by_email", lambda self, email: ("ou_bot_me", None))
    _store_with(tmp_path / "data", [])
    rc = _run_cli(["--data", str(tmp_path / "data"), "lark", "whoami", "--email", "ada@example.com", "--save"])
    assert rc == 1
    assert "lark_cli_open_id" in capsys.readouterr().out

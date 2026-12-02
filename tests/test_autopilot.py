"""`dbox/agents/autopilot.py`: one unattended round.

Nothing here touches the network or a model: `do_refresh=False` skips the
watcher layer, options are written straight into the `generations` table the
way `dbox/agents/generate.py` would have, and replies go through a fake
channel that records instead of sending.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from dbox import cli, config as config_mod, db as db_mod, policy as policy_mod, refresh as refresh_mod
from dbox.agents import autopilot, execute as execute_mod, generate as generate_mod
from dbox.notify import base as notify_base
from dbox.store import Store

WHITELISTED = "ou_teammate"


# ---- fixtures / helpers ----


class FakeChannel:
    """Records what it was asked to send; `kinds=()` means it handles nothing."""

    name = "fake"

    def __init__(self, kinds: tuple[str, ...] = (notify_base.LARK_THREAD, notify_base.LARK_CHAT)) -> None:
        self.kinds = kinds
        self.sent: list[tuple[notify_base.ReplyTarget, str]] = []
        self.fail: str | None = None

    def handles(self, target: notify_base.ReplyTarget) -> bool:
        return target.kind in self.kinds

    def send_reply(self, target: notify_base.ReplyTarget, text: str) -> str:
        if self.fail:
            raise notify_base.SendError(self.fail)
        self.sent.append((target, text))
        return f"已回复 {target.label}"


class FakeNotifier:
    def __init__(self) -> None:
        self.pushed: list[tuple[str, str, str]] = []
        self.fail: str | None = None

    def push_confirm(self, raw_item: dict[str, Any], option: dict[str, Any], reason: str) -> str:
        if self.fail:
            raise notify_base.SendError(self.fail)
        self.pushed.append((str(raw_item.get("id")), str(option.get("title")), reason))
        return f"om_{raw_item.get('id')}"


def _item(item_id: str = "D01", **over: Any) -> dict[str, Any]:
    """An item that is mine to move and has a refreshed Lark thread to reply into."""
    raw: dict[str, Any] = {
        "id": item_id, "title": f"事项 {item_id}", "kind": "回复", "priority": "P1",
        "status": "todo", "who": "", "due": None, "next": "", "context": "",
        "links": [], "watch": [{"type": "lark_thread", "thread": "omt_demo"}],
        "history": [], "unread": False,
        "watch_state": {
            "lark_thread:omt_demo": {
                "label": "设计评审话题", "fp": "m2", "summary": "最新 对方：那就这样定？",
                "ball_in_my_court": True, "checked": "2026-12-02 09:00",
                "recent": [
                    {"id": "om_1", "time": "1764600000000", "who": "我", "mine": True, "text": "我先看一下"},
                    {"id": "om_2", "time": "1764640000000", "who": "对方", "mine": False, "text": "那就这样定？"},
                ],
            },
        },
    }
    raw.update(over)
    return raw


def _seed(tmp_path: Path, items: list[dict[str, Any]]) -> tuple[Store, sqlite3.Connection]:
    store = Store(tmp_path)
    store.save({"version": 1, "items": items, "last_refresh": None})
    return store, db_mod.connect(tmp_path)


def _options(conn: sqlite3.Connection, raw_item: dict[str, Any], options: list[dict[str, Any]],
             *, basis_hash: str | None = None) -> None:
    """Writes a `generations` row the way `generate.cache_put()` does — keyed
    on the item's *current* situation fingerprint, which is the only thing
    autopilot will act on. Pass `basis_hash` to simulate a generation that
    predates a change to the item."""
    conn.execute(
        "INSERT INTO generations (item_id, basis_hash, kind, summary, situation, options_json, model, created_at)"
        " VALUES (?, ?, 'suggest', '', '', ?, 'fake', '2026-12-02 09:00:00')",
        (str(raw_item["id"]), basis_hash or generate_mod.basis_hash(generate_mod.basis(raw_item)),
         json.dumps(options, ensure_ascii=False)),
    )
    conn.commit()


def _option(title: str, actions: list[dict[str, Any]], **over: Any) -> dict[str, Any]:
    return {"title": title, "detail": "", "why": "", "confidence": 1.0,
            "recommended": True, "actions": actions, **over}


def _run(store, conn, config=None, **kw):
    kw.setdefault("do_refresh", False)
    kw.setdefault("do_think", False)
    return autopilot.run_once(store, conn, config or {}, data_dir=store.data_dir, **kw)


def _reload(tmp_path: Path, item_id: str = "D01") -> dict[str, Any]:
    for raw in Store(tmp_path).load(force=True)["items"]:
        if raw["id"] == item_id:
            return raw
    raise AssertionError(item_id)


# ---- auto / ask split ----


def test_auto_option_runs_and_is_reported_as_handled(tmp_path: Path) -> None:
    item = _item()
    store, conn = _seed(tmp_path, [item])
    _options(conn, item, [_option("标记完成", [{"type": "status", "to": "done"}])])

    result = _run(store, conn)

    assert [row["item_id"] for row in result["auto"]] == ["D01"]
    assert result["ask"] == [] and result["undecided"] == [] and result["errors"] == []
    assert autopilot.needs_you(result) == 0
    raw = _reload(tmp_path)
    assert raw["status"] == "done"
    assert raw["history"][-1]["note"].startswith("agent 已做：标记完成")


def test_ask_option_executes_nothing_and_marks_the_item_pending(tmp_path: Path) -> None:
    """The reply names a date, so policy asks whatever the tier is — and the
    action must not have run anyway."""
    item = _item()
    store, conn = _seed(tmp_path, [item])
    _options(conn, item, [_option("答复上线窗口", [{"type": "reply", "to": WHITELISTED, "text": "12-05 前上线"}])])
    channel = FakeChannel()

    result = _run(store, conn, {"policy": "aggressive", "contacts": {"whitelist": [WHITELISTED]}},
                  channels=[channel])

    assert [row["item_id"] for row in result["ask"]] == ["D01"]
    assert result["auto"] == [] and result["errors"] == []
    assert autopilot.needs_you(result) == 1
    assert channel.sent == []  # nothing was sent
    raw = _reload(tmp_path)
    assert raw["history"] == []  # and nothing was recorded as done
    assert raw["pending_confirm"]["title"] == "答复上线窗口"


@pytest.mark.parametrize("action", [{"type": "shell", "cmd": "echo hi"},
                                    {"type": "run", "text": "去核实一下"},
                                    {"type": "delete"}])
def test_actions_with_no_executor_are_handed_back_not_marked_pending(
    tmp_path: Path, action: dict[str, Any]
) -> None:
    """This box proposes shell commands and agent runs, it doesn't carry them
    out — so there is nothing to confirm either, and confirming would only
    fail later. Never executed under any policy tier."""
    item = _item()
    store, conn = _seed(tmp_path, [item])
    _options(conn, item, [_option("要你自己来", [action])])

    result = _run(store, conn, {"policy": "aggressive"}, notifier=FakeNotifier())

    assert len(result["undecided"]) == 1
    assert "处理器" in result["undecided"][0]["reason"]
    assert result["auto"] == [] and result["ask"] == [] and result["errors"] == []
    raw = _reload(tmp_path)
    assert raw["history"] == [] and "pending_confirm" not in raw


def test_a_single_ask_action_blocks_the_whole_option(tmp_path: Path) -> None:
    """Decided as a whole: the reply names a date, so the priority bump that
    would have been fine on its own doesn't run either."""
    item = _item()
    store, conn = _seed(tmp_path, [item])
    _options(conn, item, [_option("提优先级并答复", [
        {"type": "priority", "to": "P0"},
        {"type": "reply", "to": WHITELISTED, "text": "12-05 前给你"},
    ])])
    channel = FakeChannel()

    result = _run(store, conn, {"policy": "aggressive", "contacts": {"whitelist": [WHITELISTED]}},
                  channels=[channel])

    assert len(result["ask"]) == 1
    assert channel.sent == []
    assert _reload(tmp_path).get("priority") == "P1"  # the low-risk half didn't run on its own


# ---- replies ----


def test_whitelisted_reply_is_sent_through_the_channel(tmp_path: Path) -> None:
    item = _item()
    store, conn = _seed(tmp_path, [item])
    _options(conn, item, [_option("回一句确认收到", [{"type": "reply", "to": WHITELISTED, "text": "收到，我来跟"}])])
    channel = FakeChannel()

    result = _run(store, conn, {"policy": "balanced", "contacts": {"whitelist": [WHITELISTED]}},
                  channels=[channel])

    assert len(result["auto"]) == 1
    assert [text for _, text in channel.sent] == ["收到，我来跟"]
    target = channel.sent[0][0]
    assert (target.kind, target.message_id, target.thread) == (notify_base.LARK_THREAD, "om_2", True)
    assert "已回复 设计评审话题" in _reload(tmp_path)["history"][-1]["note"]


def test_reply_to_a_contact_outside_the_whitelist_asks_instead_of_sending(tmp_path: Path) -> None:
    item = _item()
    store, conn = _seed(tmp_path, [item])
    _options(conn, item, [_option("回一句确认收到", [{"type": "reply", "to": "ou_stranger", "text": "收到"}])])
    channel = FakeChannel()

    result = _run(store, conn, {"policy": "balanced", "contacts": {"whitelist": [WHITELISTED]}},
                  channels=[channel])

    assert len(result["ask"]) == 1
    assert channel.sent == []


def test_reply_with_no_usable_channel_is_left_for_the_user_not_attempted(tmp_path: Path) -> None:
    """No channel can reach the conversation, so there is nothing to confirm
    either — a confirmation card would only move the dead end one step later."""
    item = _item()
    store, conn = _seed(tmp_path, [item])
    _options(conn, item, [_option("回一句", [{"type": "reply", "to": WHITELISTED, "text": "收到"}])])
    notifier = FakeNotifier()

    result = _run(store, conn, {"contacts": {"whitelist": [WHITELISTED]}},
                  channels=[FakeChannel(kinds=())], notifier=notifier)

    assert len(result["undecided"]) == 1
    assert "通道" in result["undecided"][0]["reason"]
    assert notifier.pushed == [] and result["errors"] == []
    assert "pending_confirm" not in _reload(tmp_path)


def test_reply_on_an_item_with_no_conversation_is_left_for_the_user(tmp_path: Path) -> None:
    item = _item(watch=[{"type": "jira", "key": "AB-1"}], watch_state={})
    store, conn = _seed(tmp_path, [item])
    _options(conn, item, [_option("回一句", [{"type": "reply", "text": "收到"}])])

    result = _run(store, conn, {"policy": "aggressive"}, channels=[FakeChannel()])

    assert len(result["undecided"]) == 1
    assert "没有可回复的会话" in result["undecided"][0]["reason"]


def test_a_failing_channel_is_reported_as_an_error_and_the_round_continues(tmp_path: Path) -> None:
    items = [_item("D01"), _item("D02")]
    store, conn = _seed(tmp_path, items)
    for raw in items:
        _options(conn, raw, [_option("回一句", [{"type": "reply", "to": WHITELISTED, "text": "收到"}])])
    channel = FakeChannel()
    channel.fail = "Lark 发送失败：230027"

    result = _run(store, conn, {"policy": "aggressive", "contacts": {"whitelist": [WHITELISTED]}},
                  channels=[channel])

    assert [row["item_id"] for row in result["errors"]] == ["D01", "D02"]
    assert result["auto"] == []
    assert _reload(tmp_path, "D01")["history"] == []  # a failed send writes no "agent 已做"


# ---- confirmation cards ----


def test_ask_pushes_a_confirmation_card_when_a_notifier_is_configured(tmp_path: Path) -> None:
    item = _item()
    store, conn = _seed(tmp_path, [item])
    _options(conn, item, [_option("答复上线窗口", [{"type": "reply", "to": WHITELISTED, "text": "12-05 前上线"}])])
    notifier = FakeNotifier()

    result = _run(store, conn, {"contacts": {"whitelist": [WHITELISTED]}},
                  channels=[FakeChannel()], notifier=notifier)

    assert [item for item, _, _ in notifier.pushed] == ["D01"]
    assert result["ask"][0]["pushed"] is True


def test_a_failed_card_push_is_an_error_but_the_item_stays_pending(tmp_path: Path) -> None:
    item = _item()
    store, conn = _seed(tmp_path, [item])
    _options(conn, item, [_option("答复上线窗口", [{"type": "reply", "to": WHITELISTED, "text": "12-05 前上线"}])])
    notifier = FakeNotifier()
    notifier.fail = "lark.user_id 没配"

    result = _run(store, conn, {"contacts": {"whitelist": [WHITELISTED]}},
                  channels=[FakeChannel()], notifier=notifier)

    assert len(result["errors"]) == 1 and len(result["ask"]) == 1
    assert result["ask"][0]["pushed"] is False
    assert "pending_confirm" in _reload(tmp_path)  # still visible in the TUI as ★ 待确认


def test_an_item_already_waiting_on_you_is_not_asked_again(tmp_path: Path) -> None:
    item = _item(pending_confirm={"title": "答复上线窗口", "reason": "r", "actions": []})
    store, conn = _seed(tmp_path, [item])
    _options(conn, item, [_option("标记完成", [{"type": "status", "to": "done"}])])
    notifier = FakeNotifier()

    result = _run(store, conn, notifier=notifier)

    assert result["ask"][0]["reason"] == autopilot.ALREADY_PENDING_REASON
    assert notifier.pushed == []
    assert _reload(tmp_path)["status"] == "todo"  # the pending option wasn't overridden either


# ---- candidate selection ----


def test_finished_and_waiting_items_are_left_alone(tmp_path: Path) -> None:
    items = [
        _item("D01", status="done"), _item("D02", status="archived"),
        _item("D03", status="waiting"), _item("D04", status="waiting", unread=True),
        _item("D05", status="todo"),
    ]
    store, conn = _seed(tmp_path, items)
    for raw in items:
        _options(conn, raw, [_option("标记完成", [{"type": "status", "to": "done"}])])

    result = _run(store, conn)

    assert sorted(row["item_id"] for row in result["auto"]) == ["D04", "D05"]


def test_candidates_are_ordered_by_priority_then_due(tmp_path: Path) -> None:
    items = [
        _item("D01", priority="P2"), _item("D02", priority="P0"),
        _item("D03", priority="P1", due="2026-12-01"), _item("D04", priority="P1"),
    ]
    assert [raw["id"] for raw in autopilot.candidates(items)] == ["D02", "D03", "D04", "D01"]
    assert [raw["id"] for raw in autopilot.candidates(items, limit=2)] == ["D02", "D03"]


def test_an_item_with_no_generated_options_needs_a_person(tmp_path: Path) -> None:
    item = _item(next="自己想想")
    store, conn = _seed(tmp_path, [item])

    result = _run(store, conn)

    assert result["undecided"][0]["reason"] == autopilot.NO_OPTIONS_REASON
    assert result["auto"] == []


def test_options_generated_for_an_older_situation_are_not_acted_on(tmp_path: Path) -> None:
    """The whole point of unattended execution is that it reflects where the
    item stands *now*. A generation from before the situation moved on stays
    visible in the TUI/on a card (a person can judge it), but autopilot asks
    for a fresh one instead of running it."""
    item = _item()
    store, conn = _seed(tmp_path, [item])
    _options(conn, item, [_option("标记完成", [{"type": "status", "to": "done"}])],
             basis_hash="stale-situation")

    result = _run(store, conn)

    assert result["undecided"][0]["reason"] == autopilot.NO_OPTIONS_REASON
    assert result["auto"] == []
    assert _reload(tmp_path)["status"] == "todo"
    # ...and the row is still there for a human to look at
    assert generate_mod.latest_options(conn, "D01")[0]["title"] == "标记完成"


def test_every_reported_item_says_what_the_option_would_do(tmp_path: Path) -> None:
    """`plan` is what the CLI prints for a `--dry-run` line, in the same
    wording `execute.py` writes into the history after a real run."""
    item = _item()
    store, conn = _seed(tmp_path, [item])
    _options(conn, item, [_option("标记完成", [{"type": "status", "to": "done"}])])

    result = _run(store, conn, dry_run=True)

    assert result["auto"][0]["plan"] == "状态改为 done"


def test_the_fallback_option_has_nothing_to_run(tmp_path: Path) -> None:
    item = _item()
    store, conn = _seed(tmp_path, [item])
    _options(conn, item, [_option("自己输入决策", [])])

    result = _run(store, conn)

    assert result["undecided"][0]["reason"] == execute_mod.NO_ACTIONS_REASON


def test_only_the_recommended_option_is_run(tmp_path: Path) -> None:
    item = _item()
    store, conn = _seed(tmp_path, [item])
    _options(conn, item, [
        _option("标记完成", [{"type": "status", "to": "done"}]),
        _option("提到 P0", [{"type": "priority", "to": "P0"}], recommended=False),
    ])

    _run(store, conn)

    raw = _reload(tmp_path)
    assert raw["status"] == "done"
    assert raw["priority"] == "P1"


# ---- dry run ----


def test_dry_run_decides_but_changes_nothing(tmp_path: Path) -> None:
    items = [_item("D01"), _item("D02")]
    store, conn = _seed(tmp_path, items)
    _options(conn, items[0], [_option("标记完成", [{"type": "status", "to": "done"}])])
    _options(conn, items[1], [_option("答复上线窗口", [{"type": "reply", "to": WHITELISTED, "text": "12-05 前上线"}])])
    notifier = FakeNotifier()
    channel = FakeChannel()

    result = _run(store, conn, {"contacts": {"whitelist": [WHITELISTED]}},
                  channels=[channel], notifier=notifier, dry_run=True)

    assert [row["item_id"] for row in result["auto"]] == ["D01"]
    assert [row["item_id"] for row in result["ask"]] == ["D02"]
    assert result["auto"][0]["planned"] is True
    assert channel.sent == [] and notifier.pushed == []
    assert _reload(tmp_path, "D01")["status"] == "todo"
    assert "pending_confirm" not in _reload(tmp_path, "D02")


def test_dry_run_channel_keeps_a_reply_option_plannable(tmp_path: Path) -> None:
    """Without a channel a reply would be reported as undeliverable, which
    would make `--dry-run` useless for exactly the options it matters for."""
    item = _item()
    store, conn = _seed(tmp_path, [item])
    _options(conn, item, [_option("回一句", [{"type": "reply", "to": WHITELISTED, "text": "收到"}])])

    result = _run(store, conn, {"policy": "aggressive", "contacts": {"whitelist": [WHITELISTED]}},
                  channels=[notify_base.DryRunChannel()], dry_run=True)

    assert len(result["auto"]) == 1 and result["undecided"] == []


def test_dry_run_still_refreshes_and_generates(tmp_path: Path, monkeypatch) -> None:
    """`--dry-run` is deliberately not a complete no-op: it skips acting,
    writing, sending and pushing, but still does the two read/generate steps
    the decisions come from. A preview that skipped them would report
    "nothing to do" for every item the real round would generate options for
    and then act on — the one way a safety preview must not be wrong."""
    item = _item()
    store, conn = _seed(tmp_path, [item])
    calls: list[bool] = []

    def fake_refresh(_store, _config, *, dry_run=False, **_kw):
        calls.append(dry_run)
        return refresh_mod.RefreshResult(changed_ids=["D01"], items=[item])

    def fake_generate_all(*_a, **_kw):
        return [{"item_id": "D01", "status": "ok"}]

    monkeypatch.setattr(autopilot.refresh_mod, "refresh", fake_refresh)
    monkeypatch.setattr(autopilot.generate_mod, "generate_all", fake_generate_all)

    result = _run(store, conn, do_refresh=True, do_think=True, dry_run=True)

    assert calls == [True]  # refresh ran, and was told not to save
    assert result["changed"] == ["D01"] and result["generated"] == 1


def test_dry_run_plans_against_the_refreshed_state_not_the_unwritten_store(
    tmp_path: Path, monkeypatch
) -> None:
    """A `--dry-run` refresh saves nothing, so `items.json` still describes the
    item as it was *before* the fetch. Planning from that file would drop the
    item the refresh just woke (waiting → todo) out of the round entirely, and
    the preview would promise "needs you" for something the real round handles
    on its own — the one way a safety preview must not be wrong."""
    stale = _item("D01", status="waiting")
    stale["watch_state"]["lark_thread:omt_demo"].update(fp="m1", ball_in_my_court=False)
    woken = _item("D01")  # what the refresh produced: todo, unread, new fingerprint
    woken["unread"] = True

    store, conn = _seed(tmp_path, [stale])
    _options(conn, woken, [_option("标记完成", [{"type": "status", "to": "done"}])])
    monkeypatch.setattr(
        autopilot.refresh_mod, "refresh",
        lambda _s, _c, **_kw: refresh_mod.RefreshResult(changed_ids=["D01"], items=[woken]),
    )

    result = _run(store, conn, do_refresh=True, dry_run=True)

    assert [row["item_id"] for row in result["auto"]] == ["D01"]
    assert result["undecided"] == [] and result["ask"] == []
    assert _reload(tmp_path)["status"] == "waiting"  # still nothing written


# ---- think step ----


def test_think_step_generates_options_for_items_that_have_none(tmp_path: Path) -> None:
    """The pool is empty by default, so `generate_all()` reports
    `pool_exhausted` without running anything — what this checks is that
    autopilot asks for generation at all, and keeps going when it yields
    nothing."""
    item = _item()
    store, conn = _seed(tmp_path, [item])

    result = _run(store, conn, do_think=True)

    assert result["generated"] == 0
    assert result["undecided"][0]["reason"] == autopilot.NO_OPTIONS_REASON


# ---- policy whitelist resolution ----


def test_whitelist_matches_the_action_target(tmp_path: Path) -> None:
    config = {"contacts": {"whitelist": [WHITELISTED]}}
    assert policy_mod.contact_whitelisted({"type": "reply", "to": WHITELISTED}, config=config) is True
    assert policy_mod.contact_whitelisted({"type": "reply", "to": "ou_other"}, config=config) is False


def test_whitelist_falls_back_to_the_item_who_field_and_needs_everyone(tmp_path: Path) -> None:
    config = {"contacts": {"whitelist": ["甲", "乙"]}}
    action = {"type": "reply", "text": "收到"}
    assert policy_mod.contact_whitelisted(action, raw_item={"who": "甲"}, config=config) is True
    assert policy_mod.contact_whitelisted(action, raw_item={"who": "甲、乙"}, config=config) is True
    assert policy_mod.contact_whitelisted(action, raw_item={"who": "甲、丙"}, config=config) is False
    assert policy_mod.contact_whitelisted(action, raw_item={"who": ""}, config=config) is False


def test_empty_whitelist_whitelists_nobody(tmp_path: Path) -> None:
    assert policy_mod.contact_whitelisted({"type": "reply", "to": WHITELISTED}, config={}) is False


def test_option_level_whitelist_requires_every_reply_in_it(tmp_path: Path) -> None:
    config = {"contacts": {"whitelist": [WHITELISTED]}}
    one = _option("回两个人", [{"type": "reply", "to": WHITELISTED, "text": "a"}])
    two = _option("回两个人", [{"type": "reply", "to": WHITELISTED, "text": "a"},
                            {"type": "reply", "to": "ou_other", "text": "b"}])
    none = _option("标记完成", [{"type": "status", "to": "done"}])
    assert policy_mod.option_contact_whitelisted(one, config=config) is True
    assert policy_mod.option_contact_whitelisted(two, config=config) is False
    assert policy_mod.option_contact_whitelisted(none, config=config) is False


# ---- CLI ----


@pytest.fixture()
def _isolated_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config_mod.paths, "config_file", lambda: tmp_path / "unused-config.toml")


def test_cli_requires_once(_isolated_config, tmp_path: Path, capsys) -> None:
    assert cli.main(["--data", str(tmp_path), "autopilot"]) == 2
    assert "--once" in capsys.readouterr().out


def test_cli_dry_run_prints_the_summary(_isolated_config, tmp_path: Path, capsys) -> None:
    items = [_item("D01"), _item("D02")]
    store, conn = _seed(tmp_path, items)
    _options(conn, items[0], [_option("标记完成", [{"type": "status", "to": "done"}])])
    del store
    conn.close()

    rc = cli.main(["--data", str(tmp_path), "autopilot", "--once", "--dry-run", "--no-refresh", "--no-think"])

    out = capsys.readouterr().out
    assert rc == 0
    assert "已自动处理 1 项 / 需要你决定 1 项" in out
    assert "dry-run" in out
    assert Store(tmp_path).load(force=True)["items"][0]["status"] == "todo"


def test_cli_lark_flag_without_credentials_explains_itself(_isolated_config, tmp_path: Path, capsys) -> None:
    _seed(tmp_path, [_item()])[1].close()

    rc = cli.main(["--data", str(tmp_path), "autopilot", "--once", "--lark", "--no-refresh", "--no-think"])

    assert rc == 1
    assert "lark.app_id" in capsys.readouterr().out

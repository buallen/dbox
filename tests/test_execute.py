from pathlib import Path
from typing import Any

import pytest

from dbox.agents.execute import (
    ACTOR_AGENT, ACTOR_USER, NO_ACTIONS_REASON, decide_option, execute_option, run_option_actions,
)
from dbox.notify import base as notify_base
from dbox.store import Store


def _seed(tmp_path: Path, item: dict) -> Store:
    store = Store(tmp_path)
    store.save({"version": 1, "items": [item], "last_refresh": None})
    return store


def _item(tmp_path: Path, item_id: str = "D01") -> dict:
    store = Store(tmp_path)
    data = store.load()
    for raw in data["items"]:
        if raw["id"] == item_id:
            return raw
    raise AssertionError(f"{item_id} not found")


def test_auto_status_action_runs_and_writes_history(tmp_path: Path) -> None:
    store = _seed(tmp_path, {"id": "D01", "title": "t", "status": "todo", "history": []})
    option = {"title": "关闭此项", "actions": [{"type": "status", "to": "done"}]}

    result = execute_option(store, "D01", option, policy="balanced")

    assert result["decision"] == "auto"
    raw = _item(tmp_path)
    assert raw["status"] == "done"
    assert raw["history"][-1]["by"] == "agent"
    assert raw["history"][-1]["note"].startswith("agent 已做：关闭此项")


def test_auto_next_action_records_the_agent_as_its_author(tmp_path: Path) -> None:
    """`next_by` is what keeps `generate.basis()` from reading the agent's own
    "下一步" as new activity (see tests/test_generate.py)."""
    store = _seed(tmp_path, {"id": "D01", "title": "t", "status": "todo", "history": []})
    option = {"title": "定下一步", "actions": [{"type": "next", "text": "先核实口径"}]}

    result = execute_option(store, "D01", option, policy="balanced")

    assert result["decision"] == "auto"
    raw = _item(tmp_path)
    assert raw["next"] == "先核实口径"
    assert raw["next_by"] == ACTOR_AGENT


def test_next_action_run_for_the_user_records_the_user_as_its_author(tmp_path: Path) -> None:
    """The path `dbox/lark/bot.py` takes once the person has picked or
    confirmed the option: it's their decision, so it counts as a change of
    situation rather than the agent talking to itself."""
    store = _seed(tmp_path, {"id": "D01", "title": "t", "status": "todo", "history": []})
    option = {"title": "定下一步", "actions": [{"type": "next", "text": "按方案 A 推进"}]}

    run_option_actions(store, "D01", option, actor=ACTOR_USER)

    raw = _item(tmp_path)
    assert raw["next"] == "按方案 A 推进"
    assert raw["next_by"] == ACTOR_USER


def test_ask_decision_runs_nothing_and_marks_pending_confirm(tmp_path: Path) -> None:
    store = _seed(tmp_path, {"id": "D01", "title": "t", "status": "todo", "history": []})
    option = {"title": "回复确认上线窗口", "actions": [{"type": "reply", "to": "ou_xxx", "text": "12-05 前上线"}]}

    result = execute_option(store, "D01", option, policy="balanced", contact_whitelisted=True)

    assert result["decision"] == "ask"
    raw = _item(tmp_path)
    assert raw["history"] == []  # nothing executed
    assert raw["pending_confirm"]["title"] == "回复确认上线窗口"
    assert "日期" in raw["pending_confirm"]["reason"] or "commitment" in raw["pending_confirm"]["reason"]


def test_shell_action_always_asks_regardless_of_policy(tmp_path: Path) -> None:
    store = _seed(tmp_path, {"id": "D01", "title": "t", "status": "todo", "history": []})
    option = {"title": "跑一条 shell", "actions": [{"type": "shell", "cmd": "echo hi"}]}

    result = execute_option(store, "D01", option, policy="aggressive")

    assert result["decision"] == "ask"
    assert _item(tmp_path)["history"] == []


def test_auto_reply_uses_injected_handler(tmp_path: Path) -> None:
    store = _seed(tmp_path, {"id": "D01", "title": "t", "status": "todo", "history": []})
    option = {"title": "回复白名单联系人", "actions": [{"type": "reply", "to": "ou_xxx", "text": "收到"}]}
    calls = []

    def fake_reply(action: dict) -> str:
        calls.append(action)
        return "已发送"

    result = execute_option(
        store, "D01", option,
        policy="balanced", contact_whitelisted=True,
        handlers={"reply": fake_reply},
    )

    assert result["decision"] == "auto"
    assert calls == [{"type": "reply", "to": "ou_xxx", "text": "收到"}]
    assert result["results"] == ["已发送"]
    assert "已发送" in _item(tmp_path)["history"][-1]["note"]


def test_auto_action_with_no_handler_raises(tmp_path: Path) -> None:
    store = _seed(tmp_path, {"id": "D01", "title": "t", "status": "todo", "history": []})
    option = {"title": "回复白名单联系人", "actions": [{"type": "reply", "to": "ou_xxx", "text": "收到"}]}

    with pytest.raises(ValueError):
        execute_option(store, "D01", option, policy="balanced", contact_whitelisted=True)


def test_low_confidence_option_asks_even_under_aggressive_policy(tmp_path: Path) -> None:
    store = _seed(tmp_path, {"id": "D01", "title": "t", "status": "todo", "history": []})
    option = {"title": "低置信度回复", "confidence": 0.2, "actions": [{"type": "reply", "to": "ou_yyy", "text": "ok"}]}

    result = execute_option(store, "D01", option, policy="aggressive")

    assert result["decision"] == "ask"


def test_option_with_no_actions_asks_without_mutating_store(tmp_path: Path) -> None:
    store = _seed(tmp_path, {"id": "D01", "title": "t", "status": "todo", "history": []})
    option = {"title": "自己输入决策"}

    result = execute_option(store, "D01", option, policy="aggressive")

    assert result["decision"] == "ask"
    raw = _item(tmp_path)
    assert raw["history"] == []
    assert "pending_confirm" not in raw


def test_multi_action_option_all_or_nothing_when_one_action_needs_confirmation(tmp_path: Path) -> None:
    store = _seed(tmp_path, {"id": "D01", "title": "t", "status": "todo", "history": []})
    option = {
        "title": "改优先级并回复",
        "actions": [
            {"type": "priority", "to": "P0"},
            {"type": "shell", "cmd": "rm -rf /"},
        ],
    }

    result = execute_option(store, "D01", option, policy="aggressive")

    assert result["decision"] == "ask"
    raw = _item(tmp_path)
    assert raw.get("priority") != "P0"  # the low-risk action didn't run partially
    assert raw["history"] == []


# ---- decide_option: the policy half, with no side effects ----


def test_decide_option_does_not_touch_the_store(tmp_path: Path) -> None:
    """`dbox autopilot --once --dry-run` plans through this, so it must not
    mark anything pending or execute anything."""
    store = _seed(tmp_path, {"id": "D01", "title": "t", "status": "todo", "history": []})
    option = {"title": "回复确认上线窗口", "actions": [{"type": "reply", "to": "ou_xxx", "text": "12-05 前上线"}]}

    decision = decide_option(option, policy="aggressive", contact_whitelisted=True)

    assert decision["decision"] == "ask"
    raw = _item(tmp_path)
    assert raw["history"] == [] and "pending_confirm" not in raw
    assert store.load(force=True)["items"][0]["status"] == "todo"


def test_decide_option_with_no_actions_is_not_a_proposal(tmp_path: Path) -> None:
    assert decide_option({"title": "自己输入决策"}) == {"decision": "ask", "reason": NO_ACTIONS_REASON}


# ---- reply target resolution (dbox/notify/base.py) ----


def _thread_state(**over: Any) -> dict[str, Any]:
    state = {
        "label": "设计评审话题", "fp": "m2",
        "recent": [
            {"id": "om_1", "time": "1764600000000", "who": "我", "mine": True, "text": "我先看一下"},
            {"id": "om_2", "time": "1764640000000", "who": "对方", "mine": False, "text": "那就这样定？"},
        ],
    }
    state.update(over)
    return state


def test_reply_target_in_a_thread_answers_its_latest_message() -> None:
    target = notify_base.resolve_reply_target({"watch_state": {"lark_thread:omt_x": _thread_state()}})

    assert target is not None
    assert (target.kind, target.message_id, target.thread) == (notify_base.LARK_THREAD, "om_2", True)
    assert target.label == "设计评审话题"


def test_reply_target_in_a_chat_quotes_the_other_party() -> None:
    """A chat reply has to attach to *their* last message — answering your own
    would quote the wrong thing."""
    state = _thread_state(label="某个群", recent=[
        {"id": "om_2", "time": "1764640000000", "who": "对方", "mine": False, "text": "那就这样定？"},
        {"id": "om_3", "time": "1764650000000", "who": "我", "mine": True, "text": "稍等"},
    ])

    target = notify_base.resolve_reply_target({"watch_state": {"lark_chat:oc_x|": state}})

    assert target is not None
    assert (target.kind, target.message_id, target.thread) == (notify_base.LARK_CHAT, "om_2", False)
    assert "对方：那就这样定？" in target.quote


def test_reply_target_prefers_a_thread_over_a_chat_and_mail() -> None:
    item = {"watch_state": {
        "mail_thread:mt_x": _thread_state(label="邮件"),
        "lark_chat:oc_x|": _thread_state(label="某个群"),
        "lark_thread:omt_x": _thread_state(label="设计评审话题"),
    }}

    assert notify_base.resolve_reply_target(item).kind == notify_base.LARK_THREAD


def test_no_reply_target_without_a_refreshed_conversation() -> None:
    assert notify_base.resolve_reply_target({"watch_state": {}}) is None
    assert notify_base.resolve_reply_target({"watch_state": {"jira:AB-1": {"summary": "Open"}}}) is None
    # watched, but never refreshed: no message id to reply to yet
    assert notify_base.resolve_reply_target({"watch_state": {"lark_thread:omt_x": {"label": "x"}}}) is None
    # last refresh failed: its `recent` is stale/absent, don't answer into it
    assert notify_base.resolve_reply_target(
        {"watch_state": {"lark_thread:omt_x": _thread_state(error="lark-cli 超时")}}) is None


def test_mail_only_item_resolves_but_has_no_channel() -> None:
    """Replying to mail needs the mail API, which no channel here implements —
    so it reports "no channel" rather than silently answering elsewhere."""
    item = {"watch_state": {"mail_thread:mt_x": _thread_state(label="邮件会话")}}

    target = notify_base.resolve_reply_target(item)
    assert target is not None and target.kind == notify_base.MAIL_THREAD

    ok, why = notify_base.can_reply(item, channels=[_LarkOnlyChannel()])
    assert ok is False and "通道" in why


class _LarkOnlyChannel:
    name = "fake-lark"

    def __init__(self) -> None:
        self.sent: list[tuple[notify_base.ReplyTarget, str]] = []

    def handles(self, target: notify_base.ReplyTarget) -> bool:
        return target.kind in (notify_base.LARK_THREAD, notify_base.LARK_CHAT)

    def send_reply(self, target: notify_base.ReplyTarget, text: str) -> str:
        self.sent.append((target, text))
        return f"已回复 {target.label}：{text}"


# ---- the reply handler execute.py actually runs ----


def _item_with_thread(tmp_path: Path) -> Store:
    return _seed(tmp_path, {
        "id": "D01", "title": "t", "status": "todo", "history": [],
        "watch": [{"type": "lark_thread", "thread": "omt_x"}],
        "watch_state": {"lark_thread:omt_x": _thread_state()},
    })


def test_auto_reply_goes_out_through_the_channel_and_into_the_history(tmp_path: Path) -> None:
    store = _item_with_thread(tmp_path)
    raw = _item(tmp_path)
    channel = _LarkOnlyChannel()
    option = {"title": "回一句确认收到", "actions": [{"type": "reply", "to": "ou_xxx", "text": "收到，我来跟"}]}

    result = execute_option(
        store, "D01", option, policy="balanced", contact_whitelisted=True,
        handlers=notify_base.handlers_for(raw, channels=[channel]),
    )

    assert result["decision"] == "auto"
    assert [text for _, text in channel.sent] == ["收到，我来跟"]
    assert "已回复 设计评审话题" in _item(tmp_path)["history"][-1]["note"]


def test_reply_handler_refuses_an_empty_body(tmp_path: Path) -> None:
    store = _item_with_thread(tmp_path)
    raw = _item(tmp_path)
    option = {"title": "回一句", "actions": [{"type": "reply", "to": "ou_xxx", "text": "   "}]}

    with pytest.raises(notify_base.SendError):
        execute_option(store, "D01", option, policy="aggressive",
                       handlers=notify_base.handlers_for(raw, channels=[_LarkOnlyChannel()]))

    assert _item(tmp_path)["history"] == []


def test_reply_handler_without_a_reachable_conversation_raises_a_value_error(tmp_path: Path) -> None:
    """`SendError` is a `ValueError`, which is what every caller around
    `run_option_actions()` already catches."""
    store = _seed(tmp_path, {"id": "D01", "title": "t", "status": "todo", "history": [], "watch_state": {}})
    raw = _item(tmp_path)
    option = {"title": "回一句", "actions": [{"type": "reply", "text": "收到"}]}

    with pytest.raises(ValueError, match="没有可回复的会话"):
        execute_option(store, "D01", option, policy="aggressive",
                       handlers=notify_base.handlers_for(raw, channels=[_LarkOnlyChannel()]))


def test_shell_has_no_handler_even_after_a_human_confirmed_it(tmp_path: Path) -> None:
    """`dbox/policy.py` always asks about `shell`, and confirming it still
    doesn't run it: this package proposes commands, it doesn't execute them.
    The error says so rather than failing silently."""
    store = _item_with_thread(tmp_path)
    raw = _item(tmp_path)
    option = {"title": "跑一条 shell", "actions": [{"type": "shell", "cmd": "echo hi"}]}

    with pytest.raises(ValueError, match="shell"):
        run_option_actions(store, "D01", option, actor=ACTOR_USER,
                           handlers=notify_base.handlers_for(raw, channels=[_LarkOnlyChannel()]))


def test_dry_run_channel_records_instead_of_sending(tmp_path: Path) -> None:
    store = _item_with_thread(tmp_path)
    raw = _item(tmp_path)
    channel = notify_base.DryRunChannel()
    option = {"title": "回一句", "actions": [{"type": "reply", "to": "ou_xxx", "text": "收到"}]}

    result = execute_option(store, "D01", option, policy="aggressive",
                            handlers=notify_base.handlers_for(raw, channels=[channel]))

    assert result["decision"] == "auto"
    assert [text for _, text in channel.sent] == ["收到"]
    assert "dry-run" in _item(tmp_path)["history"][-1]["note"]

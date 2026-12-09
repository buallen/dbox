"""[me] lark_cli_open_id 为空时，引擎认不出哪条 Lark 消息是我发的。

这时 refresh/discover 不能做 Lark 发现、不能按 Lark 消息叫醒事项（否则我自己的
消息会被当成对方的回复）；输出第一行醒目地说出缺什么，别的来源照常，退出码 0。
Lark 里回「刷新」照常补选项、推卡，回给我的文字里带上这条提醒。
"""
from __future__ import annotations

import pytest

from dbox.engine import core

ME_CLI = "ou_me_cli"          # 与 conftest 里 Ada Wu 的 lark-cli open_id 相同


@pytest.fixture
def no_cli_id(engine, reconfigure):
    return reconfigure(me={"name": "Ada Wu", "aliases": ["Ada", "Ada Wu", "Wu Ada"], "email": "ada.wu@example.com",
                           "lark_open_id": "ou_me_bot", "lark_cli_open_id": "", "github": ""})


def _my_thread_message():
    return {"message_id": "om_1", "create_time": "2026-12-09 10:00", "deleted": False,
            "sender": {"id": ME_CLI, "name": "Ada Wu", "sender_type": "user"},
            "content": "我这边已经处理好了", "mentions": []}


def _waiting_item():
    return {"id": "D01", "title": "等对方确认", "status": "waiting", "priority": "P1",
            "watch": [{"type": "lark_thread", "thread": "omt_1", "label": "话题"}],
            "watch_state": {}, "history": []}


def test_discover_skips_lark_and_keeps_other_sources(no_cli_id, monkeypatch):
    calls = []
    monkeypatch.setattr(core, "lark_json", lambda args: (calls.append(args), ([], None))[1])
    monkeypatch.setattr(core, "_recent_chat_msgs", lambda: calls.append("recent") or [])
    seen = []
    for name in ("discover_mail", "discover_tasks", "discover_jira", "discover_claude"):
        monkeypatch.setattr(core, name, lambda db, keys, quiet=False, n=name: seen.append(n) or [])
    core.discover({"items": []}, quiet=True)
    assert calls == []                                    # 没有去 Lark 搜消息
    assert seen == ["discover_mail", "discover_tasks", "discover_jira", "discover_claude"]
    assert "lark" in core.SOURCE_ERRORS


def test_refresh_does_not_take_my_own_lark_message_as_a_reply(no_cli_id, monkeypatch):
    monkeypatch.setenv("DBOX_NO_DISCOVER", "1")
    calls = []
    monkeypatch.setattr(core, "lark_json", lambda args: (calls.append(args), ([_my_thread_message()], None))[1])
    db = {"items": [_waiting_item()]}
    changed = core.refresh(db, quiet=True)
    it = db["items"][0]
    assert calls == []
    assert it["status"] == "waiting" and changed == []
    st = next(iter(it["watch_state"].values()))
    assert core.LARK_ME_MISSING in st["error"]
    assert "lark" in core.SOURCE_ERRORS


def test_refresh_does_not_wake_on_stored_lark_messages(no_cli_id, monkeypatch):
    monkeypatch.setenv("DBOX_NO_DISCOVER", "1")
    monkeypatch.setattr(core, "lark_json", lambda args: (None, "网络不通"))   # 查不到新消息，旧快照留着
    it = _waiting_item()
    it["watch_state"] = {"lark_thread:omt_1": {"label": "话题", "recent": [
        {"id": "om_1", "time": "2026-12-09 10:00", "who": "Ada Wu", "kan": False, "text": "我这边已经处理好了"}]}}
    db = {"items": [it]}
    core.refresh(db, quiet=True)
    assert db["items"][0]["status"] == "waiting"


def test_refresh_command_warns_on_the_first_line_and_exits_zero(no_cli_id, monkeypatch, capsys):
    for name in ("discover_mail", "discover_tasks", "discover_jira", "discover_claude"):
        monkeypatch.setattr(core, name, lambda db, keys, quiet=False: [])
    core.save({"items": [], "last_refresh": ""})
    core.main(["refresh"])                                  # 不抛 SystemExit：退出码 0
    first = capsys.readouterr().out.splitlines()[0]
    assert first.startswith("⚠") and "dbox lark whoami --save" in first
    assert core.load().get("last_refresh")                 # 其余部分照常做完并保存了


def test_lark_refresh_command_still_pushes_and_carries_the_warning(no_cli_id, monkeypatch):
    from types import SimpleNamespace

    from dbox.engine import larkd
    monkeypatch.setattr(larkd.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=0, stdout=core.LARK_ME_WARNING + "\n已刷新 0 个跟踪点，0 项有新动态：无\n", stderr=""))
    pushed = []
    monkeypatch.setattr(larkd, "push", lambda *a, **k: (pushed.append(1), ([], []))[1])
    ag = SimpleNamespace(pregenerate=lambda *a, **k: (1, 1, []))
    msg = larkd.refresh_and_push(core, ag)
    assert pushed == [1]
    assert "dbox lark whoami --save" in msg and "补出选项 1/1" in msg


def test_configured_id_refreshes_lark_normally(engine, monkeypatch):
    monkeypatch.setenv("DBOX_NO_DISCOVER", "1")
    monkeypatch.setattr(core, "lark_json", lambda args: ([_my_thread_message()], None))
    db = {"items": [_waiting_item()]}
    core.refresh(db, quiet=True)
    st = next(iter(db["items"][0]["watch_state"].values()))
    assert not st.get("error")
    assert "lark" not in core.SOURCE_ERRORS

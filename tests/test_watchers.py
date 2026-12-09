"""Watcher plugin tests. All external commands (lark-cli/curl/gh) are faked by
monkeypatching `dbox.watchers.base.run_command` — no network access.
"""
from __future__ import annotations

import json
from pathlib import Path

from dbox import watchers
from dbox.models import Watch
from dbox.watchers import base


def _config(**overrides) -> dict:
    cfg = {
        "lark": {"cli": "lark-cli", "user_id": "ou_kan"},
        "jira": {"base_url": "https://example.atlassian.net", "user_cmd": "echo kan", "token_cmd": "echo tok"},
        "github": {"cli": "gh", "user": "kan-gh"},
        "claude": {"home": "~/.claude"},
    }
    cfg.update(overrides)
    return cfg


def test_registry_has_all_seven_types() -> None:
    for t in ("lark_chat", "lark_thread", "claude_session", "jira", "gh_pr", "mail_thread", "lark_task"):
        assert watchers.get(t) is not None, t


# ---------- lark_chat ----------

def test_lark_chat_ball_in_my_court_when_other_replied_last(monkeypatch) -> None:
    payload = {"ok": True, "data": {"messages": [
        {"message_id": "m1", "create_time": "2026-12-01T10:00:00", "sender": {"id": "ou_kan"}, "content": "问一下"},
        {"message_id": "m2", "create_time": "2026-12-01T10:05:00",
         "sender": {"id": "ou_other", "name": "Alice"}, "content": "这是回复"},
    ]}}
    monkeypatch.setattr(base, "run_command", lambda args, timeout=60: (json.dumps(payload), None))
    watch = Watch(type="lark_chat", extra={"chat": "oc_1"})
    state = watchers.get("lark_chat").fetch(watch, _config())
    assert state.ball_in_my_court is True
    assert state.fingerprint == "m2"
    assert "Alice" in state.summary
    assert state.error is None


def test_lark_chat_from_filter_drops_others(monkeypatch) -> None:
    payload = {"ok": True, "data": {"messages": [
        {"message_id": "m1", "create_time": "2026-12-01T10:00:00", "sender": {"id": "ou_kan"}, "content": "问一下"},
        {"message_id": "m2", "create_time": "2026-12-01T10:05:00",
         "sender": {"id": "ou_noise", "name": "Bot"}, "content": "噪音"},
    ]}}
    monkeypatch.setattr(base, "run_command", lambda args, timeout=60: (json.dumps(payload), None))
    watch = Watch(type="lark_chat", extra={"chat": "oc_1", "from": ["Alice"]})
    state = watchers.get("lark_chat").fetch(watch, _config())
    assert state.ball_in_my_court is False
    assert state.fingerprint == "m1"


def test_lark_chat_propagates_command_error(monkeypatch) -> None:
    monkeypatch.setattr(base, "run_command", lambda args, timeout=60: (None, "lark-cli 超时"))
    watch = Watch(type="lark_chat", extra={"chat": "oc_1"})
    state = watchers.get("lark_chat").fetch(watch, _config())
    assert state.error == "lark-cli 超时"


# ---------- lark_thread ----------

def test_lark_thread_uses_threads_messages_list(monkeypatch) -> None:
    seen_args = []
    payload = {"ok": True, "data": {"messages": [
        {"message_id": "t1", "create_time": "2026-12-01T09:00:00",
         "sender": {"id": "ou_other", "name": "Bob"}, "content": "看一下这个"},
    ]}}

    def fake(args, timeout=60):
        seen_args.append(args)
        return json.dumps(payload), None

    monkeypatch.setattr(base, "run_command", fake)
    watch = Watch(type="lark_thread", extra={"thread": "th_1"})
    state = watchers.get("lark_thread").fetch(watch, _config())
    assert state.ball_in_my_court is True
    assert "+threads-messages-list" in seen_args[0]
    assert "th_1" in seen_args[0]


# ---------- jira ----------

def test_jira_closed_hint_and_fingerprint(monkeypatch) -> None:
    def fake(args, timeout=60):
        if args[0] == "curl":
            return json.dumps({"fields": {"status": {"name": "Done"}, "assignee": {"displayName": "Kan"}}}), None
        return "secret-value", None

    monkeypatch.setattr(base, "run_command", fake)
    watch = Watch(type="jira", extra={"key": "CB-1"})
    state = watchers.get("jira").fetch(watch, _config())
    assert state.closed_hint is True
    assert "CB-1" in state.summary
    assert state.fingerprint == "Done|Kan"


def test_jira_missing_credentials_is_error(monkeypatch) -> None:
    monkeypatch.setattr(base, "run_command", lambda args, timeout=60: (None, "no secret"))
    watch = Watch(type="jira", extra={"key": "CB-1"})
    state = watchers.get("jira").fetch(watch, _config())
    assert state.error


# ---------- gh_pr ----------

def test_github_pr_stale_review_sets_ball_in_my_court(monkeypatch) -> None:
    payload = {
        "state": "OPEN", "isDraft": False, "headRefOid": "abcdef1234", "reviewDecision": "CHANGES_REQUESTED",
        "reviews": [{"author": {"login": "kan-gh"}, "state": "APPROVED", "commit": {"oid": "0000000000"}}],
    }
    monkeypatch.setattr(base, "run_command", lambda args, timeout=60: (json.dumps(payload), None))
    watch = Watch(type="gh_pr", extra={"repo": "o/r", "number": 7, "review": True})
    state = watchers.get("gh_pr").fetch(watch, _config())
    assert state.ball_in_my_court is True
    assert state.closed_hint is False


def test_github_pr_closed_hint_on_merge(monkeypatch) -> None:
    payload = {"state": "MERGED", "isDraft": False, "headRefOid": "abcdef1234", "reviewDecision": None, "reviews": []}
    monkeypatch.setattr(base, "run_command", lambda args, timeout=60: (json.dumps(payload), None))
    watch = Watch(type="gh_pr", extra={"repo": "o/r", "number": 7})
    state = watchers.get("gh_pr").fetch(watch, _config())
    assert state.closed_hint is True


# ---------- mail_thread ----------

def test_mail_thread_ball_in_my_court_when_last_is_from_other(monkeypatch) -> None:
    payload = {"data": {"messages": [
        {"message_id": "e1", "internal_date": "1700000000000", "folder_id": "SENT",
         "head_from": {"name": "Kan"}, "subject": "s", "body_plain_text": "你好"},
        {"message_id": "e2", "internal_date": "1700000100000", "folder_id": "INBOX",
         "head_from": {"name": "Alice"}, "subject": "s", "body_plain_text": "回信了"},
    ]}}
    monkeypatch.setattr(base, "run_command", lambda args, timeout=60: ("tip: ok\n" + json.dumps(payload), None))
    watch = Watch(type="mail_thread", extra={"thread": "th_mail"})
    state = watchers.get("mail_thread").fetch(watch, _config())
    assert state.ball_in_my_court is True
    assert state.fingerprint == "2|e2"


# ---------- lark_task ----------

def test_lark_task_done_sets_closed_hint(monkeypatch) -> None:
    payload = {"data": {"task": {
        "completed_at": "1700000000000", "due": {"timestamp": "1700000000000"}, "summary": "跟进这件事",
    }}}
    monkeypatch.setattr(base, "run_command", lambda args, timeout=60: (json.dumps(payload), None))
    watch = Watch(type="lark_task", extra={"guid": "g1"})
    state = watchers.get("lark_task").fetch(watch, _config())
    assert state.closed_hint is True
    assert "已完成" in state.summary


# ---------- claude_session (pure file I/O, no command faking needed) ----------

def test_claude_session_ball_in_my_court_when_assistant_waits(tmp_path: Path) -> None:
    session_file = tmp_path / "sess.jsonl"
    lines = [
        json.dumps({"type": "summary"}),
        json.dumps({"type": "user", "uuid": "u1", "timestamp": "2026-12-01T01:00:00Z",
                    "message": {"content": "帮我查一下"}}),
        json.dumps({"type": "assistant", "uuid": "a1", "timestamp": "2026-12-01T01:01:00Z",
                    "message": {"content": [{"type": "text", "text": "查完了，要不要继续？"}]}}),
    ]
    session_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    watch = Watch(type="claude_session", extra={"sid": "sess", "path": str(session_file)})
    state = watchers.get("claude_session").fetch(watch, _config())
    assert state.ball_in_my_court is True
    assert state.fingerprint == "a1"


def test_claude_session_missing_path_is_error(tmp_path: Path) -> None:
    watch = Watch(type="claude_session", extra={"sid": "missing", "path": "/nonexistent/x.jsonl"})
    state = watchers.get("claude_session").fetch(watch, _config(claude={"home": str(tmp_path)}))
    assert state.error


# ---------- [time] tz instead of a hardcoded +8 ----------

def test_lark_chat_start_time_follows_the_configured_zone(monkeypatch) -> None:
    seen = []
    monkeypatch.setattr(base, "run_command", lambda args, timeout=60: (seen.append(args), (json.dumps({"ok": True, "data": {"messages": []}}), None))[1])
    for zone, offset in (("UTC", "+00:00"), ("Asia/Tokyo", "+09:00")):
        watchers.get("lark_chat").fetch(Watch(type="lark_chat", extra={"chat": "oc_1"}), _config(time={"tz": zone}))
        args = seen[-1]
        assert args[args.index("--start") + 1].endswith(offset), args


def test_lark_task_due_date_follows_the_configured_zone(monkeypatch) -> None:
    # 2026-12-01 20:00 UTC = 12-02 05:00 in Tokyo
    payload = {"data": {"task": {"completed_at": "0", "due": {"timestamp": "1796155200000"}, "summary": "s"}}}
    monkeypatch.setattr(base, "run_command", lambda args, timeout=60: (json.dumps(payload), None))
    watch = Watch(type="lark_task", extra={"guid": "g1"})
    assert "截止 12-01" in watchers.get("lark_task").fetch(watch, _config(time={"tz": "UTC"})).summary
    assert "截止 12-02" in watchers.get("lark_task").fetch(watch, _config(time={"tz": "Asia/Tokyo"})).summary

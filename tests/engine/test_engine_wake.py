"""Waiting / snoozed items come back to My turn when the counterpart replies.

Engine-level home of the rule the removed dbox/refresh.py carried (its four
tests in tests/test_refresh.py): any waiting or snoozed item — whoever
snoozed it — returns to todo on a new reply, the snooze deadline is cleared,
and a reply you had already seen when you last acted on the item yourself
does not count.
"""
from __future__ import annotations

import copy

import pytest

from dbox import config as config_mod
from dbox.engine import conf, core

KEY = "lark_chat:oc_1"
WATCH = {"type": "lark_chat", "chat": "oc_1"}


@pytest.fixture(autouse=True)
def _engine(tmp_path):
    conf.configure(copy.deepcopy(config_mod.DEFAULTS), tmp_path)


def _item(status, history=(), **extra):
    it = {"id": "D1", "title": "t", "status": status, "history": list(history),
          "watch": [WATCH], "watch_state": {KEY: {"fp": "old"}}}
    it.update(extra)
    return it


def _snap(time="2026-12-01 10:00", **flags):
    msg = {"id": "m2", "time": time, "who": "Bob", "text": "好了", **flags}
    return {"fp": "new", "ball_in_my_court": True, "recent": [msg]}


def test_manual_snooze_wakes_on_any_new_reply():
    it = _item("snoozed", snooze_until="2026-12-20 10:00")     # snoozed by you, not by the bot
    core._apply_snap(it, KEY, WATCH, _snap(), [])
    assert it["status"] == "todo"
    assert "snooze_until" not in it
    assert it["history"][-1]["note"].endswith("暂缓 → 轮到我")


def test_reply_you_had_seen_when_you_last_acted_does_not_wake():
    for status in ("waiting", "snoozed"):
        it = _item(status, [{"at": "2026-12-01 11:00:00", "by": "kan", "note": "snoozed"}])
        changed = []
        core._apply_snap(it, KEY, WATCH, _snap("2026-12-01 10:00"), changed)
        assert it["status"] == status, status
        assert it["unread"] is True and changed == ["D1"]      # still flagged as changed, just not moved


def test_reply_after_you_last_acted_wakes():
    it = _item("waiting", [{"at": "2026-12-01 11:00:00", "by": "tui", "note": "waiting"}])
    core._apply_snap(it, KEY, WATCH, _snap("2026-12-01 12:00"), [])
    assert it["status"] == "todo"
    assert it["history"][-1]["note"].endswith("等对方 → 轮到我")


def test_todo_item_status_is_left_alone():
    it = _item("todo")
    core._apply_snap(it, KEY, WATCH, _snap(), [])
    assert it["status"] == "todo"
    assert it["history"] == []


def test_first_snapshot_is_only_a_baseline():
    it = _item("waiting")
    it["watch_state"] = {}
    core._apply_snap(it, KEY, WATCH, _snap(), [])
    assert it["status"] == "waiting" and it["watch_state"][KEY]["baseline"] is True


def test_my_own_watcher_message_flagged_mine_does_not_count_as_a_reply():
    """Plugin watchers flag my messages `mine`: my own later message is not "the other side replied"."""
    it = _item("waiting", [{"at": "2026-12-01 11:00", "by": "kan", "note": "waiting"}])
    snap = _snap("2026-12-01T10:00:00")
    snap["recent"].append({"id": "m3", "time": "2026-12-01T12:00:00", "who": "我", "mine": True, "text": "ok"})
    core._apply_snap(it, KEY, WATCH, snap, [])
    assert it["status"] == "waiting"


def test_iso_reply_time_after_my_last_action_wakes():
    it = _item("snoozed", [{"at": "2026-12-01 11:00", "by": "kan", "note": "snoozed"}])
    core._apply_snap(it, KEY, WATCH, _snap("2026-12-01T12:00:00"), [])
    assert it["status"] == "todo"

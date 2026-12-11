"""dbox/bucket.py — the one rule for which tab an item shows under."""
from dbox import bucket


def _item(status, **kw):
    return {"id": "D1", "status": status, "history": [], **kw}


def _reply(who_is_me, at):
    return {"watch_state": {"lark_thread:x": {"recent": [{"time": at, "who": "me" if who_is_me else "Dave",
                                                           "me": who_is_me}]}}}


def test_running_wins_over_every_status():
    for st in ("todo", "waiting", "snoozed", "done"):
        assert bucket.bucket_of(_item(st), "running") == "running"
        assert bucket.bucket_of(_item(st), "queued") == "running"


def test_plain_statuses():
    assert bucket.bucket_of(_item("todo")) == "todo"
    assert bucket.bucket_of(_item("waiting")) == "waiting"
    assert bucket.bucket_of(_item("snoozed")) == "snoozed"
    assert bucket.bucket_of(_item("done")) == "ended"
    assert bucket.bucket_of(_item("archived"), "done") == "ended"


def test_waiting_comes_back_when_they_replied_even_after_a_failed_run():
    it = _item("waiting", **_reply(False, "2026-12-09 10:00"))
    assert bucket.bucket_of(it, "failed") == "todo"
    assert bucket.bucket_of(it, "done") == "todo"


def test_waiting_stays_once_you_acted_after_the_reply():
    it = _item("waiting", **_reply(False, "2026-12-09 10:00"))
    it["history"] = [{"at": "2026-12-09 10:05", "by": "me", "note": "x"}]
    assert bucket.bucket_of(it) == "waiting"
    it["history"] = [{"at": "2026-12-09 10:05", "by": "tui", "note": "x"}]
    assert bucket.bucket_of(it) == "waiting"
    assert bucket.bucket_of(_item("waiting", **_reply(True, "2026-12-09 10:00"))) == "waiting"


def test_pending_confirm_is_my_turn():
    assert bucket.bucket_of(_item("waiting", pending_confirm={"label": "x"})) == "todo"


def _thread(*msgs):
    return {"watch_state": {"lark_thread:x": {"recent": list(msgs)}}}


def test_own_message_flagged_mine_keeps_waiting():
    # the Lark / mail / session watchers mark your own messages with `mine`
    it = _item("waiting", **_thread({"time": "2026-12-09 10:00", "who": "Dave", "mine": False},
                                    {"time": "2026-12-09 10:05", "who": "me", "mine": True}))
    assert bucket.unanswered_reply(it) is None
    assert bucket.bucket_of(it) == "waiting"


def test_own_message_flagged_kan_or_me_still_recognised():
    for flag in ("kan", "me"):
        it = _item("waiting", **_thread({"time": "2026-12-09 10:00", "who": "Dave"},
                                        {"time": "2026-12-09 10:05", "who": "me", flag: True}))
        assert bucket.unanswered_reply(it) is None, flag
        assert bucket.bucket_of(it) == "waiting", flag


def test_their_reply_after_mine_still_pulls_back():
    for flag in ("mine", "kan", "me"):
        it = _item("waiting", **_thread({"time": "2026-12-09 10:00", "who": "me", flag: True},
                                        {"time": "2026-12-09 10:05", "who": "Dave", "mine": False}))
        assert bucket.unanswered_reply(it)["who"] == "Dave", flag
        assert bucket.bucket_of(it) == "todo", flag


def test_preparing_hides_my_turn_items():
    # 12-11：还没出好选项的事项完全隐藏（不在任何分类，也不在「执行中」）
    assert bucket.bucket_of(_item("todo"), preparing=True) == bucket.PREPARING
    assert bucket.bucket_of(_item("waiting", **_reply(False, "2026-12-09 10:00")), preparing=True) == bucket.PREPARING
    assert bucket.PREPARING not in bucket.BUCKETS
    # 真在执行的照旧在「执行中」
    assert bucket.bucket_of(_item("todo"), "running", preparing=True) == "running"


def test_preparing_never_holds_back_a_decision_or_moves_other_tabs():
    assert bucket.bucket_of(_item("todo", pending_confirm=True), preparing=True) == "todo"
    assert bucket.bucket_of(_item("waiting"), preparing=True) == "waiting"
    assert bucket.bucket_of(_item("snoozed"), preparing=True) == "snoozed"
    assert bucket.bucket_of(_item("done"), preparing=True) == "ended"


def test_prepare_grace_is_ten_minutes_from_the_latest_change():
    from datetime import datetime
    assert bucket.PREPARE_GRACE_MIN == 10
    marks = ["2026-12-11 09:00", None, "", "2026-12-11 09:20"]   # 取最晚的 09:20
    assert bucket.within_prepare_grace(marks, datetime(2026, 12, 11, 9, 29))
    assert not bucket.within_prepare_grace(marks, datetime(2026, 12, 11, 9, 30))
    assert not bucket.within_prepare_grace([None, "bad"], datetime(2026, 12, 11, 9, 0))   # 无从计时不藏

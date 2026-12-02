"""`dbox lark push`: who gets pushed, who gets pushed only once, and when
pushing stays quiet.

The whole point of this command is restraint, so the tests are mostly about
what it *doesn't* send: an item that isn't waiting on you, the same options
twice, anything at all inside quiet hours.
"""
from datetime import datetime
from pathlib import Path

import pytest

from dbox import db
from dbox.agents import generate, options as options_mod
from dbox.lark import cards, commands, push
from dbox.store import Store

QUIET_NIGHT = {"lark": {"user_id": "ou_me", "quiet_from": "22:00", "quiet_to": "08:00"}}
QUIET_DAY = {"lark": {"user_id": "ou_me", "quiet_from": "11:30", "quiet_to": "19:00"}}
NO_QUIET = {"lark": {"user_id": "ou_me"}}


class FakeClient:
    def __init__(self, error: str | None = None) -> None:
        self.sent: list[tuple[str, dict]] = []
        self.error = error
        self._n = 0

    def send_card(self, receive_id, card):
        self._n += 1
        if self.error:
            return None, self.error
        self.sent.append((receive_id, card))
        return f"om_{self._n}", None


class _ReplyClient:
    """Enough of a client for `commands.handle()` to answer `/dbox <id>`."""

    def reply_card(self, message_id, card, thread=False):
        return "om_reply", None

    def reply_text(self, message_id, text, thread=False):
        return None


def _store(tmp_path: Path) -> Store:
    store = Store(tmp_path)
    store.save({
        "version": 1,
        "items": [
            {"id": "D01", "title": "核对发布清单", "kind": "跟进", "priority": "P1", "status": "todo",
             "next": "跟产品确认范围", "history": []},
            {"id": "D02", "title": "回复客户工单", "kind": "回复", "priority": "P0", "status": "waiting",
             "next": "等对方确认", "unread": True, "history": []},
            {"id": "D03", "title": "等对方回复，没有新动静", "priority": "P1", "status": "waiting",
             "next": "", "history": []},
            {"id": "D04", "title": "已完成的旧事项", "priority": "P2", "status": "done", "next": "", "history": []},
        ],
        "last_refresh": None,
    })
    return store


def _conn(tmp_path: Path):
    return db.connect(tmp_path)


def _generate_options(conn, item_id: str, title: str) -> int:
    """One `generations` row for `item_id`, returning its gid."""
    return generate.cache_put(
        conn, item_id, "basis-1", {"summary": f"{item_id} 的来龙去脉", "situation": ""},
        options=options_mod.normalize([{"label": title, "actions": [{"type": "note", "text": "x"}]}]),
    )


# ---- quiet hours ----


def test_no_quiet_hours_configured_means_push_whenever() -> None:
    assert push.in_quiet_hours(NO_QUIET, datetime(2026, 12, 2, 3, 0)) == (False, "")


def test_quiet_window_inside_one_day() -> None:
    quiet, why = push.in_quiet_hours(QUIET_DAY, datetime(2026, 12, 2, 14, 0))
    assert quiet is True
    assert "11:30" in why and "19:00" in why
    assert push.in_quiet_hours(QUIET_DAY, datetime(2026, 12, 2, 19, 0))[0] is False
    assert push.in_quiet_hours(QUIET_DAY, datetime(2026, 12, 2, 11, 29))[0] is False


def test_quiet_window_crossing_midnight_covers_both_sides() -> None:
    assert push.in_quiet_hours(QUIET_NIGHT, datetime(2026, 12, 2, 23, 30))[0] is True
    assert push.in_quiet_hours(QUIET_NIGHT, datetime(2026, 12, 2, 2, 0))[0] is True
    assert push.in_quiet_hours(QUIET_NIGHT, datetime(2026, 12, 2, 9, 0))[0] is False


def test_equal_ends_are_an_empty_window_not_a_full_day_mute() -> None:
    config = {"lark": {"quiet_from": "09:00", "quiet_to": "09:00"}}
    assert push.quiet_window(config) is None
    assert push.in_quiet_hours(config, datetime(2026, 12, 2, 9, 0))[0] is False


def test_malformed_quiet_hour_raises_instead_of_being_ignored() -> None:
    with pytest.raises(ValueError, match="lark.quiet_from"):
        push.quiet_window({"lark": {"quiet_from": "半夜", "quiet_to": "08:00"}})


# ---- candidates ----


def test_candidates_are_the_items_waiting_on_me_most_urgent_first(tmp_path: Path) -> None:
    rows = push.candidates(_store(tmp_path), _conn(tmp_path), NO_QUIET)
    # D02 (unread) before D01 (P1); D03 isn't waiting on me, D04 is done
    assert [row["item_id"] for row in rows] == ["D02", "D01"]


def test_candidate_cards_always_offer_close_and_snooze(tmp_path: Path) -> None:
    rows = push.candidates(_store(tmp_path), _conn(tmp_path), NO_QUIET)
    action = next(e for e in rows[0]["card"]["elements"] if e["tag"] == "action")
    labels = [b["text"]["content"] for b in action["actions"]]
    assert cards.CLOSE_LABEL in labels and cards.SNOOZE_LABEL in labels


def test_candidates_respect_the_limit(tmp_path: Path) -> None:
    assert len(push.candidates(_store(tmp_path), _conn(tmp_path), NO_QUIET, limit=1)) == 1


def test_candidate_uses_generated_options_and_their_gid(tmp_path: Path) -> None:
    conn = _conn(tmp_path)
    gid = _generate_options(conn, "D01", "派 agent 核对")
    row = next(r for r in push.candidates(_store(tmp_path), conn, NO_QUIET) if r["item_id"] == "D01")
    assert row["gid"] == gid
    assert "派 agent 核对" in str(row["card"])
    assert "D01 的来龙去脉" in str(row["card"])  # the generation's summary is the description


# ---- dedup ----


def test_an_already_pushed_option_set_is_not_pushed_again(tmp_path: Path) -> None:
    store, conn, client = _store(tmp_path), _conn(tmp_path), FakeClient()
    first = push.push(store, conn, NO_QUIET, client)
    assert first["sent"] == ["D02", "D01"]
    assert push.push(store, conn, NO_QUIET, client)["sent"] == []


def test_new_options_for_a_pushed_item_are_pushed_again(tmp_path: Path) -> None:
    store, conn, client = _store(tmp_path), _conn(tmp_path), FakeClient()
    push.push(store, conn, NO_QUIET, client)
    _generate_options(conn, "D01", "换个做法")
    assert push.push(store, conn, NO_QUIET, client)["sent"] == ["D01"]


def test_answering_dbox_id_in_chat_does_not_cancel_that_items_first_push(tmp_path: Path) -> None:
    """An on-demand reply card is indexed in the same `lark_cards` table a push
    dedupes on. Filing a placeholder reply under `gid` 0 — the slot that means
    "already pushed once" — made an item nobody had generated options for
    permanently invisible to `push`."""
    store, conn = _store(tmp_path), _conn(tmp_path)
    commands.handle(_ReplyClient(), "om_asked", "/dbox D01", store, conn=conn)
    assert "D01" in [row["item_id"] for row in push.candidates(store, conn, NO_QUIET)]


def test_answering_dbox_id_does_suppress_a_push_of_the_same_generation(tmp_path: Path) -> None:
    """The reader has seen exactly these options already, in the reply."""
    store, conn = _store(tmp_path), _conn(tmp_path)
    _generate_options(conn, "D01", "派 agent 核对")
    commands.handle(_ReplyClient(), "om_asked", "/dbox D01", store, conn=conn)
    assert "D01" not in [row["item_id"] for row in push.candidates(store, conn, NO_QUIET)]


# ---- sending ----


def test_push_sends_to_the_configured_user_and_records_the_card(tmp_path: Path) -> None:
    store, conn, client = _store(tmp_path), _conn(tmp_path), FakeClient()
    result = push.push(store, conn, NO_QUIET, client, limit=1)
    assert [receiver for receiver, _ in client.sent] == ["ou_me"]
    assert result["errors"] == []
    row = conn.execute("SELECT item_id, gid, message_id FROM lark_cards").fetchone()
    assert (row["item_id"], row["gid"], row["message_id"]) == ("D02", 0, "om_1")


def test_a_failed_send_is_reported_and_not_recorded(tmp_path: Path) -> None:
    store, conn = _store(tmp_path), _conn(tmp_path)
    result = push.push(store, conn, NO_QUIET, FakeClient(error="230001 forbidden"), limit=1)
    assert result["sent"] == []
    assert result["errors"] == [("D02", "230001 forbidden")]
    assert conn.execute("SELECT COUNT(*) AS n FROM lark_cards").fetchone()["n"] == 0


def test_push_without_a_receiver_refuses_to_guess(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="lark.user_id"):
        push.push(_store(tmp_path), _conn(tmp_path), {"lark": {}}, FakeClient())


def test_quiet_hours_hold_a_real_push(tmp_path: Path) -> None:
    store, conn, client = _store(tmp_path), _conn(tmp_path), FakeClient()
    result = push.push(store, conn, QUIET_NIGHT, client, now=datetime(2026, 12, 2, 23, 0))
    assert result["held"] is True
    assert result["sent"] == [] and not client.sent
    assert conn.execute("SELECT COUNT(*) AS n FROM lark_cards").fetchone()["n"] == 0


def test_force_pushes_inside_quiet_hours(tmp_path: Path) -> None:
    store, conn, client = _store(tmp_path), _conn(tmp_path), FakeClient()
    result = push.push(store, conn, QUIET_NIGHT, client, force=True, now=datetime(2026, 12, 2, 23, 0))
    assert result["held"] is False
    assert result["sent"] == ["D02", "D01"]


def test_dry_run_plans_inside_quiet_hours_but_sends_nothing(tmp_path: Path) -> None:
    store, conn, client = _store(tmp_path), _conn(tmp_path), FakeClient()
    result = push.push(store, conn, QUIET_NIGHT, client, dry_run=True, now=datetime(2026, 12, 2, 23, 0))
    assert result["held"] is False
    assert [row["item_id"] for row in result["planned"]] == ["D02", "D01"]
    assert result["quiet"]  # still says a real push would be held right now
    assert not client.sent
    assert conn.execute("SELECT COUNT(*) AS n FROM lark_cards").fetchone()["n"] == 0


# ---- after an autopilot round ----


def test_push_undecided_pushes_only_the_undecided_bucket(tmp_path: Path) -> None:
    store, conn, client = _store(tmp_path), _conn(tmp_path), FakeClient()
    result = {"undecided": [{"item_id": "D01"}], "ask": [{"item_id": "D02"}]}
    assert push.push_undecided(store, conn, NO_QUIET, client, result)["sent"] == ["D01"]


def test_push_undecided_with_nothing_undecided_sends_nothing(tmp_path: Path) -> None:
    store, conn, client = _store(tmp_path), _conn(tmp_path), FakeClient()
    out = push.push_undecided(store, conn, NO_QUIET, client, {"undecided": [], "ask": []})
    assert out["sent"] == [] and not client.sent

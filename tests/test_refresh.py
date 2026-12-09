"""Refresh flow tests. Drives the real `lark_chat` watcher (already covered in
test_watchers.py) with a faked `run_command`, so this file focuses on
snapshot-apply semantics: baseline, change detection, dedup, and status wakes.
"""
from __future__ import annotations

import json
from pathlib import Path

from dbox import refresh as refresh_mod
from dbox.models import Item, Watch
from dbox.store import Store
from dbox.watchers import base


def _config() -> dict:
    return {"lark": {"cli": "lark-cli", "user_id": "ou_kan"}}


def _lark_payload(last_id: str) -> dict:
    return {"ok": True, "data": {"messages": [
        {"message_id": last_id, "create_time": "2026-12-01T10:00:00",
         "sender": {"id": "ou_other", "name": "Alice"}, "content": "hi"},
    ]}}


def test_first_refresh_sets_baseline_without_marking_changed(monkeypatch) -> None:
    monkeypatch.setattr(base, "run_command", lambda args, timeout=60: (json.dumps(_lark_payload("m1")), None))
    item = Item(id="D1", title="t", watch=[Watch(type="lark_chat", extra={"chat": "oc_1"})])
    result = refresh_mod.refresh_items([item], _config())
    assert result.changed_ids == []
    assert item.unread is False
    assert item.watch_state["lark_chat:oc_1||"]["baseline"] is True


def test_second_refresh_detects_new_fingerprint_and_wakes_waiting_item(monkeypatch) -> None:
    calls = {"n": 0}

    def fake(args, timeout=60):
        calls["n"] += 1
        msg_id = "m1" if calls["n"] == 1 else "m2"
        return json.dumps(_lark_payload(msg_id)), None

    monkeypatch.setattr(base, "run_command", fake)
    item = Item(id="D1", title="t", status="waiting", watch=[Watch(type="lark_chat", extra={"chat": "oc_1"})])
    refresh_mod.refresh_items([item], _config())  # baseline
    result = refresh_mod.refresh_items([item], _config())  # new message arrives
    assert result.changed_ids == ["D1"]
    assert item.unread is True
    assert item.status == "todo"


def test_shared_watch_is_fetched_once_across_items(monkeypatch) -> None:
    calls = {"n": 0}

    def fake(args, timeout=60):
        calls["n"] += 1
        return json.dumps(_lark_payload("m1")), None

    monkeypatch.setattr(base, "run_command", fake)
    item_a = Item(id="D1", title="a", watch=[Watch(type="lark_chat", extra={"chat": "oc_shared"})])
    item_b = Item(id="D2", title="b", watch=[Watch(type="lark_chat", extra={"chat": "oc_shared"})])
    refresh_mod.refresh_items([item_a, item_b], _config())
    assert calls["n"] == 1


def test_done_and_archived_items_are_skipped(monkeypatch) -> None:
    def fail(args, timeout=60):
        raise AssertionError("should not fetch watches on done/archived items")

    monkeypatch.setattr(base, "run_command", fail)
    item = Item(id="D1", title="t", status="done", watch=[Watch(type="lark_chat", extra={"chat": "oc_1"})])
    result = refresh_mod.refresh_items([item], _config())
    assert result.changed_ids == []


def test_unknown_watch_type_records_error_without_raising() -> None:
    item = Item(id="D1", title="t", watch=[Watch(type="carrier_pigeon", extra={})])
    assert refresh_mod.refresh_items([item], _config()).changed_ids == []
    assert "未知 watch 类型" in item.watch_state["carrier_pigeon:"]["error"]


def test_snoozed_by_bot_wakes_on_reply(monkeypatch) -> None:
    calls = {"n": 0}

    def fake(args, timeout=60):
        calls["n"] += 1
        msg_id = "m1" if calls["n"] == 1 else "m2"
        return json.dumps(_lark_payload(msg_id)), None

    monkeypatch.setattr(base, "run_command", fake)
    item = Item(id="D1", title="t", status="snoozed", watch=[Watch(type="lark_chat", extra={"chat": "oc_1"})])
    item.extra["snooze_by"] = "bot"
    refresh_mod.refresh_items([item], _config())
    refresh_mod.refresh_items([item], _config())
    assert item.status == "todo"
    assert "snooze_by" not in item.extra


def test_dry_run_does_not_persist(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(base, "run_command", lambda args, timeout=60: (json.dumps(_lark_payload("m1")), None))
    store = Store(tmp_path)
    item = Item(id="D1", title="t", watch=[Watch(type="lark_chat", extra={"chat": "oc_1"})])
    store.save({"version": 1, "items": [item.to_dict()], "last_refresh": None})

    refresh_mod.refresh(store, _config(), dry_run=True)

    reloaded = store.load(force=True)
    assert "watch_state" not in reloaded["items"][0]


def test_dry_run_still_returns_the_refreshed_items(tmp_path: Path, monkeypatch) -> None:
    """Nothing is written, so the refreshed state is only reachable through
    `result.items` — `dbox autopilot --once --dry-run` plans from it, and
    re-reading the store there would mean planning on pre-refresh state."""
    calls = {"n": 0}

    def fake(args, timeout=60):
        calls["n"] += 1
        return json.dumps(_lark_payload("m1" if calls["n"] == 1 else "m2")), None

    monkeypatch.setattr(base, "run_command", fake)
    store = Store(tmp_path)
    item = Item(id="D1", title="t", status="waiting", watch=[Watch(type="lark_chat", extra={"chat": "oc_1"})])
    store.save({"version": 1, "items": [item.to_dict()], "last_refresh": None})
    refresh_mod.refresh(store, _config(), dry_run=False)  # baseline

    result = refresh_mod.refresh(store, _config(), dry_run=True)  # new message arrives

    assert result.changed_ids == ["D1"]
    assert [raw["status"] for raw in result.items] == ["todo"]  # the wake is visible
    assert store.load(force=True)["items"][0]["status"] == "waiting"  # but unwritten


def test_returned_items_are_not_the_stores_cached_list(tmp_path: Path, monkeypatch) -> None:
    """`store.save()` keeps what it is handed as its read cache, so a caller
    mutating `result.items` must not be reaching into that cache."""
    monkeypatch.setattr(base, "run_command", lambda args, timeout=60: (json.dumps(_lark_payload("m1")), None))
    store = Store(tmp_path)
    item = Item(id="D1", title="t", watch=[Watch(type="lark_chat", extra={"chat": "oc_1"})])
    store.save({"version": 1, "items": [item.to_dict()], "last_refresh": None})

    result = refresh_mod.refresh(store, _config(), dry_run=False)
    result.items[0]["status"] = "archived"

    assert store.load()["items"][0]["status"] == "todo"


def test_non_dry_run_persists(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(base, "run_command", lambda args, timeout=60: (json.dumps(_lark_payload("m1")), None))
    store = Store(tmp_path)
    item = Item(id="D1", title="t", watch=[Watch(type="lark_chat", extra={"chat": "oc_1"})])
    store.save({"version": 1, "items": [item.to_dict()], "last_refresh": None})

    refresh_mod.refresh(store, _config(), dry_run=False)

    reloaded = store.load(force=True)
    assert "lark_chat:oc_1||" in reloaded["items"][0]["watch_state"]
    assert reloaded["last_refresh"] is not None


def _two_step(monkeypatch, second_time: str = "2026-12-01T10:00:00") -> None:
    calls = {"n": 0}

    def fake(args, timeout=60):
        calls["n"] += 1
        payload = _lark_payload("m1" if calls["n"] == 1 else "m2")
        payload["data"]["messages"][0]["create_time"] = second_time
        return json.dumps(payload), None

    monkeypatch.setattr(base, "run_command", fake)


def test_manual_snooze_wakes_on_any_new_reply(monkeypatch) -> None:
    _two_step(monkeypatch)
    item = Item(id="D1", title="t", status="snoozed", watch=[Watch(type="lark_chat", extra={"chat": "oc_1"})])
    item.extra["snooze_until"] = "2026-12-20 10:00"   # snoozed by you, not by the bot
    refresh_mod.refresh_items([item], _config())
    refresh_mod.refresh_items([item], _config())
    assert item.status == "todo"
    assert "snooze_until" not in item.extra
    assert item.history[-1]["note"].endswith("暂缓 → 轮到我")


def test_reply_you_had_seen_when_you_last_acted_does_not_wake(monkeypatch) -> None:
    for status in ("waiting", "snoozed"):
        _two_step(monkeypatch, second_time="2026-12-01T10:00:00")
        item = Item(id="D1", title="t", status=status, watch=[Watch(type="lark_chat", extra={"chat": "oc_1"})])
        item.history.append({"at": "2026-12-01 11:00:00", "by": "kan", "note": "snoozed"})
        refresh_mod.refresh_items([item], _config())
        refresh_mod.refresh_items([item], _config())
        assert item.status == status, status
        assert item.unread is True  # still flagged as changed, just not moved


def test_reply_after_you_last_acted_wakes(monkeypatch) -> None:
    _two_step(monkeypatch, second_time="2026-12-01T12:00:00")
    item = Item(id="D1", title="t", status="waiting", watch=[Watch(type="lark_chat", extra={"chat": "oc_1"})])
    item.history.append({"at": "2026-12-01 11:00:00", "by": "tui", "note": "waiting"})
    refresh_mod.refresh_items([item], _config())
    refresh_mod.refresh_items([item], _config())
    assert item.status == "todo"
    assert item.history[-1]["note"].endswith("等对方 → 轮到我")


def test_todo_item_status_is_left_alone(monkeypatch) -> None:
    _two_step(monkeypatch)
    item = Item(id="D1", title="t", status="todo", watch=[Watch(type="lark_chat", extra={"chat": "oc_1"})])
    refresh_mod.refresh_items([item], _config())
    refresh_mod.refresh_items([item], _config())
    assert item.status == "todo"
    assert item.history == []

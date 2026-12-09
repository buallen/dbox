"""Refresh flow: walk every active item's watches, call the registered watcher
for each, and apply the resulting snapshot onto `Item.watch_state`.

Ported from the legacy `refresh()` / `_apply_snap()` in `~/bin/dbox`, minus the
discovery/triage step (`discover()` — folding new chats/mails/tasks into items
is the agent layer's job, not this module's) — `refresh_items()` only re-checks
watches that items already carry.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from . import watchers
from .bucket import ME_ACTORS
from .models import Item
from .store import Store

_TZ = timezone(timedelta(hours=8))
_DONE_STATUSES = ("done", "archived")
_WAKE_STATUSES = ("waiting", "snoozed")


def _is_mine(msg: dict[str, Any]) -> bool:
    # watchers flag your own messages with `mine`; stored legacy data uses `kan` / `me`
    return bool(msg.get("mine") or msg.get("me") or msg.get("kan"))


def _norm_time(value: Any) -> str:
    # message times may come as "2026-12-09T14:31:00" or "2026-12-09 14:31"; history uses a space
    return str(value or "").replace("T", " ")


def _my_last_action(item: Item) -> str:
    """When you last did something to `item` yourself (history entries by you)."""
    return max((_norm_time(h.get("at")) for h in item.history
                if isinstance(h, dict) and str(h.get("by") or "").lower() in ME_ACTORS), default="")


def _ts() -> str:
    return datetime.now(_TZ).strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class RefreshResult:
    changed_ids: list[str] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)  # watch cache key -> error
    # The items as they stand *after* the snapshots were applied, in store
    # (`items.json`) shape. `refresh()` fills this; `refresh_items()` leaves it
    # empty because it mutates the caller's own `Item` objects in place.
    #
    # It exists for `dry_run=True`, where nothing is written: a caller that
    # wanted to act on the refreshed state could only re-read the store, which
    # still holds the pre-refresh state. See `dbox/agents/autopilot.py`.
    items: list[dict[str, Any]] = field(default_factory=list)


def _watch_cache_key(watch) -> str:
    plugin = watchers.get(watch.type)
    sub_key = plugin.key(watch) if plugin else ""
    return f"{watch.type}:{sub_key}"


def _fetch(watch, config: dict[str, Any]) -> watchers.WatchState:
    plugin = watchers.get(watch.type)
    if plugin is None:
        return watchers.WatchState(error=f"未知 watch 类型 {watch.type}")
    try:
        return plugin.fetch(watch, config)
    except Exception as exc:  # noqa: BLE001 - one bad watch must not abort the refresh
        return watchers.WatchState(error=str(exc)[:300])


def _apply_snapshot(item: Item, cache_key: str, watch, snap: watchers.WatchState, result: RefreshResult) -> None:
    state = item.watch_state.setdefault(cache_key, {})
    label = watch.extra.get("label") or watchers.default_label(watch)
    if snap.error:
        state["error"] = snap.error
        state["checked"] = _ts()
        result.errors[cache_key] = snap.error
        return
    state.pop("error", None)
    prev_fp = state.get("fp")
    state.update(
        label=label, checked=_ts(), fp=snap.fingerprint, summary=snap.summary,
        ball_in_my_court=snap.ball_in_my_court, recent=snap.recent, closed_hint=snap.closed_hint,
    )
    if not prev_fp:
        state["baseline"] = True
        return
    state.pop("baseline", None)
    if prev_fp == snap.fingerprint:
        return
    item.unread = True
    item.changed_at = _ts()
    if item.id not in result.changed_ids:
        result.changed_ids.append(item.id)
    if not snap.ball_in_my_court or item.status not in _WAKE_STATUSES:
        return
    # A waiting or snoozed item — whoever snoozed it — comes back to My turn when
    # the counterpart posts something new. Only a reply you had already seen when
    # you last acted on the item yourself (closed / snoozed / re-statused it) does
    # not count; PR / Jira state changes carry no message time and always wake.
    newest = max((_norm_time(m.get("time")) for m in snap.recent or []
                  if isinstance(m, dict) and not _is_mine(m)), default="")
    if newest and newest <= _my_last_action(item):
        return
    was = "等对方" if item.status == "waiting" else "暂缓"
    item.status = "todo"
    for key in ("snooze_by", "snooze_until"):
        item.extra.pop(key, None)
    item.history.append({"at": _ts(), "by": "dbox", "note": f"{label} 有新回复，{was} → 轮到我"})


def refresh_items(
    items: list[Item], config: dict[str, Any], *, only: set[str] | None = None, max_workers: int = 8
) -> RefreshResult:
    """Re-check every watch on active (non done/archived) items, sharing one fetch
    per distinct watch across items that happen to watch the same thing."""
    result = RefreshResult()
    jobs: dict[str, Any] = {}
    active_items = [
        it for it in items if it.status not in _DONE_STATUSES and (only is None or it.id in only)
    ]
    for item in active_items:
        for watch in item.watch:
            jobs.setdefault(_watch_cache_key(watch), watch)

    keys = list(jobs)
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        snapshots = dict(zip(keys, pool.map(lambda k: _fetch(jobs[k], config), keys)))

    for item in active_items:
        for watch in item.watch:
            cache_key = _watch_cache_key(watch)
            _apply_snapshot(item, cache_key, watch, snapshots[cache_key], result)

    return result


def refresh(
    store: Store, config: dict[str, Any], *, only: set[str] | None = None, dry_run: bool = False
) -> RefreshResult:
    """Load items from `store`, refresh their watches, and save back unless `dry_run`.

    `result.items` carries the refreshed items either way, so a `dry_run`
    caller can still work from the new state it just fetched.
    """
    data = store.load()
    items = [Item.from_dict(d) for d in data.get("items", [])]
    result = refresh_items(items, config, only=only)
    result.items = [i.to_dict() for i in items]
    if not dry_run:
        # Serialized again rather than reusing `result.items`: `store.save()`
        # keeps what it is handed as its read cache, and a caller that mutates
        # the items it got back here must not reach into that cache.
        data["items"] = [i.to_dict() for i in items]
        data["last_refresh"] = _ts()
        store.save(data)
    return result

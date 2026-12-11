"""Which inbox tab an item shows under — the one rule every surface shares.

The terminal UI, the Lark push / list commands and the legacy engine used to
each decide "is this My turn?" on their own, and they drifted (an item an agent
was running still sat in My turn; a waiting item whose counterpart replied
stayed hidden when its last run had failed). This module is that decision,
once. It is deliberately dependency-free — plain dicts in, a string out — so the
legacy engine can load this very file by path instead of keeping a copy.

A stored field would not do: "running" flips when a run starts or ends, and
runs live in agent.db, so a value written into items.json goes stale at once.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Iterable

TODO, RUNNING, WAITING, SNOOZED, ENDED = "todo", "running", "waiting", "snoozed", "ended"
BUCKETS = (TODO, RUNNING, WAITING, SNOOZED, ENDED)
# Not a tab: an item whose options are still being generated is hidden everywhere
# (no tab, not "All", not counted as running) until they are ready (12-11).
PREPARING = "preparing"
# How long such an item may stay hidden, counted from its latest change (you
# edited it, a run ended, a message came in). Past this it falls back to My turn
# with its 下一步, so a generation that keeps failing cannot hide it (12-11: 30 → 10).
PREPARE_GRACE_MIN = 10
RUN_IN_FLIGHT = ("queued", "running")
_ENDED = ("done", "archived")
# history `by` values that mean "you did this yourself" (legacy writes kan, the TUI tui/user)
ME_ACTORS = ("kan", "tui", "user", "me")


def _is_me(msg: dict[str, Any]) -> bool:
    # the built-in watchers flag your own messages with `mine`; stored data from
    # older versions uses `me`, and the legacy engine writes `kan`
    return bool(msg.get("mine") or msg.get("me") or msg.get("kan"))


def unanswered_reply(item: dict[str, Any]) -> dict[str, Any] | None:
    """The counterpart's latest message if you have not acted since it, else None.

    "Acted" = you posted later in the conversation, or did something to the item
    yourself in the inbox (a history entry by you). Such an item belongs in My
    turn even while its status says waiting — otherwise the reply hides there.
    """
    msgs = [m for st in (item.get("watch_state") or {}).values() if isinstance(st, dict)
            for m in (st.get("recent") or []) if isinstance(m, dict) and m.get("time")]
    if not msgs:
        return None
    last = max(msgs, key=lambda m: str(m["time"]))
    if _is_me(last):
        return None
    mine = [str(h.get("at") or "") for h in item.get("history") or []
            if isinstance(h, dict) and str(h.get("by") or "").lower() in ME_ACTORS]
    mine += [str(m["time"]) for m in msgs if _is_me(m)]
    return last if str(last["time"]) > max(mine, default="") else None


def _ts(s: Any) -> datetime | None:
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(str(s)[:19], fmt)
        except ValueError:
            continue
    return None


def within_prepare_grace(marks: Iterable[Any], now: datetime) -> bool:
    """True while the latest of `marks` (local `%Y-%m-%d %H:%M` stamps; None/blank
    ignored) is less than PREPARE_GRACE_MIN minutes before `now`. No usable mark →
    False: with nothing to count from, the item is not held back."""
    since = max((d for d in map(_ts, marks) if d is not None), default=None)
    if since is None:
        return False
    return (now.replace(tzinfo=None) - since).total_seconds() < PREPARE_GRACE_MIN * 60


def bucket_of(item: dict[str, Any], run_status: str | None = None, *, preparing: bool = False) -> str:
    """The tab for `item`, given the status of its latest run (None if never run).

    - an agent run in flight → running (it is not your turn while it works)
    - done / archived → ended; snoozed → snoozed
    - todo → todo; waiting → todo when a decision you wrote awaits your
      confirmation or the counterpart replied and you have not acted, else waiting
    - `preparing` (the caller says the options are still being generated): an
      item that would be My turn is hidden (PREPARING, no tab) instead, so My
      turn only lists items you can act on (12-10; hidden rather than parked
      under running since 12-11). A decision awaiting your confirmation is
      never held back. Callers that cannot see options leave it False.
    """
    status = str(item.get("status") or "")
    if run_status in RUN_IN_FLIGHT:
        return RUNNING
    if status in _ENDED:
        return ENDED
    if status == "snoozed":
        return SNOOZED
    if status == "waiting" and not item.get("pending_confirm") and unanswered_reply(item) is None:
        return WAITING
    if preparing and not item.get("pending_confirm"):
        return PREPARING
    return TODO

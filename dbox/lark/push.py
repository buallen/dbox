"""`dbox lark push`: send a card for each item that is waiting on you.

Three rules decide what goes out, and all three exist to keep the box from
becoming another notification firehose:

- **Only what's yours to move.** The candidate set is exactly
  `dbox/agents/autopilot.py:candidates()` — `generate.is_mine_to_move()`, in
  priority/due order — so the terminal, the autopilot round and a push all
  agree on what "waiting on you" means.
- **Never the same card twice.** `lark_cards` already keys on
  `(item_id, gid)`; `gid` is the generation the card's options came from
  (0 for the `fallback_options()` placeholder), so a second push skips the
  item until the agent produces *new* options for it. Ported from legacy
  `dbox_lark.py:push()`, which deduped the same way. A card sent *because
  someone asked for it* is filed under `commands.REPLY_GID` instead when it
  only showed the placeholder, so `/dbox D12` can't silence D12's first push.
- **Quiet hours.** `lark.quiet_from`/`lark.quiet_to` (local time, `HH:MM`)
  hold real sends back; `--force` overrides, and `--dry-run` is never held
  because it sends nothing. Unlike the legacy script's hardcoded "only
  outside Kan's office hours" window, the default is empty: a fresh install
  pushes whenever it's asked to.

Options on a pushed card come from `commands.card_source()`'s rule (the
latest generation, placeholder only when there has never been one) rather
than `autopilot`'s stricter "generated for the situation as it is right now":
a card is read by a person who can see for themselves whether it still
applies, and an item the agent has never looked at still deserves to be
visible in Lark.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, time as dtime
from typing import Any, Sequence

from ..agents import autopilot as autopilot_mod
from ..store import Store
from . import cards, commands
from ..i18n import tr

DEFAULT_LIMIT = 10

QUIET_FROM_KEY = "quiet_from"
QUIET_TO_KEY = "quiet_to"


def _parse_hm(raw: Any, key: str) -> dtime | None:
    """`"22:30"` -> `time(22, 30)`; empty/missing -> `None`. A malformed value
    raises instead of being ignored: silently dropping a quiet-hours typo is
    how an unattended timer ends up pinging someone at 3am."""
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        hour, _, minute = text.partition(":")
        return dtime(int(hour), int(minute or 0))
    except ValueError as exc:
        raise ValueError(tr(f"lark.{key} 格式应为 HH:MM，现在是「{text}」", f"lark.{key} must be HH:MM, got “{text}”")) from exc


def quiet_window(config: dict[str, Any] | None) -> tuple[dtime, dtime] | None:
    """The configured do-not-disturb window, or `None` when there isn't one
    (either end missing, or both ends equal — an empty window, not a 24-hour
    mute, which is what someone writing the same time twice almost certainly
    did not mean)."""
    lark_cfg = (config or {}).get("lark") or {}
    start = _parse_hm(lark_cfg.get(QUIET_FROM_KEY), QUIET_FROM_KEY)
    end = _parse_hm(lark_cfg.get(QUIET_TO_KEY), QUIET_TO_KEY)
    if start is None or end is None or start == end:
        return None
    return start, end


def in_quiet_hours(config: dict[str, Any] | None, now: datetime | None = None) -> tuple[bool, str]:
    """`(是否在免打扰时段, 说明)`. Measured in the machine's own local time —
    this is about when the person next to the machine wants to be left alone,
    not about the fixed +08:00 the item timestamps use."""
    window = quiet_window(config)
    if window is None:
        return False, ""
    start, end = window
    current = (now or datetime.now()).time()
    quiet = start <= current < end if start < end else (current >= start or current < end)
    return quiet, tr(f"免打扰时段 {start.strftime('%H:%M')}–{end.strftime('%H:%M')}", f"quiet hours {start.strftime('%H:%M')}–{end.strftime('%H:%M')}")


def already_pushed(conn: sqlite3.Connection, item_id: str, gid: int) -> bool:
    return conn.execute(
        "SELECT 1 FROM lark_cards WHERE item_id=? AND gid=?", (item_id, int(gid)),
    ).fetchone() is not None


def candidates(
    store: Store, conn: sqlite3.Connection, config: dict[str, Any] | None = None, *,
    limit: int | None = DEFAULT_LIMIT, only: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """`[{"item_id", "title", "gid", "card"}]` — the cards a push would send,
    already deduped and capped. `only` names the items to consider regardless
    of whether they're "mine to move" (that's how `push_undecided()` pushes
    exactly the items an autopilot round left behind)."""
    items = [raw for raw in store.load(force=True).get("items", []) if isinstance(raw, dict)]
    if only is not None:
        wanted = {str(i) for i in only}
        hits = commands.by_urgency(raw for raw in items if str(raw.get("id") or "") in wanted)
    else:
        hits = autopilot_mod.candidates(items)

    jira_base = str(((config or {}).get("jira") or {}).get("base_url") or "")
    out: list[dict[str, Any]] = []
    for raw in hits:
        item_id = str(raw.get("id") or "")
        options, summary, gid = commands.card_source(raw, conn)
        if already_pushed(conn, item_id, gid):
            continue
        card = cards.build_item_card(raw, options, summary=summary, jira_base=jira_base)
        out.append({"item_id": item_id, "title": str(raw.get("title") or ""), "gid": gid, "card": card})
        if limit is not None and len(out) >= limit:
            break
    return out


def push(
    store: Store, conn: sqlite3.Connection, config: dict[str, Any] | None = None,
    client: Any = None, *, limit: int | None = DEFAULT_LIMIT, only: Sequence[str] | None = None,
    dry_run: bool = False, force: bool = False, now: datetime | None = None,
) -> dict[str, Any]:
    """Sends (or, with `dry_run`, plans) one round of cards.

    Returns `{"sent", "errors", "planned", "quiet", "held"}`: `planned` is
    every card that was (or would have been) sent, `quiet` the reason a real
    send is inside quiet hours (reported even for a dry run, so a preview
    tells you the timer would currently stay silent), and `held` whether that
    reason actually stopped this call.
    """
    quiet, why = in_quiet_hours(config, now)
    held = quiet and not force and not dry_run
    result: dict[str, Any] = {"sent": [], "errors": [], "planned": [], "quiet": why, "held": held}
    if held:
        return result

    rows = candidates(store, conn, config, limit=limit, only=only)
    result["planned"] = rows
    if dry_run:
        return result

    receiver = str(((config or {}).get("lark") or {}).get("user_id") or "")
    if not receiver:
        raise ValueError(tr("lark.user_id 没配，不知道该把卡片推给谁（见 docs/lark.md）", "lark.user_id is not set, so there is nobody to push cards to (see docs/lark.md)"))
    for row in rows:
        message_id, error = client.send_card(receiver, row["card"])
        if error or not message_id:
            result["errors"].append((row["item_id"], error or tr("没有返回 message_id", "no message_id returned")))
            continue
        commands.remember_card(conn, row["item_id"], message_id, row["gid"])
        result["sent"].append(row["item_id"])
    return result


def push_undecided(
    store: Store, conn: sqlite3.Connection, config: dict[str, Any] | None,
    client: Any, autopilot_result: dict[str, Any], *,
    limit: int | None = DEFAULT_LIMIT, now: datetime | None = None,
) -> dict[str, Any]:
    """The cards an autopilot round owes you: one per item in its `undecided`
    bucket — the ones where nothing could be proposed or carried out, so no
    confirmation card was pushed for them either.

    Deliberately *not* the `ask` bucket: those already got a confirmation card
    (`dbox/notify/lark.py:LarkNotifier`), or are still waiting on one from an
    earlier round, and a second card would just be noise.
    """
    ids = [row["item_id"] for row in autopilot_result.get("undecided") or [] if row.get("item_id")]
    if not ids:
        return {"sent": [], "errors": [], "planned": [], "quiet": "", "held": False}
    return push(store, conn, config, client, limit=limit, only=ids, now=now)

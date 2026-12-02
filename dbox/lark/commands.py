"""`/dbox list|search <词>|<id>` — the three recognized forms of a private
chat command, each replying with a card built from `dbox/lark/cards.py`.

`handle()` takes the Lark client as a parameter rather than importing a
concrete one, so tests pass a fake client and assert on what it recorded
instead of hitting the network. `dbox/lark/bot.py` calls `handle()` for any
top-level (non-thread) private message; it falls through to a `None`/`False`
return when the text isn't one of these three forms, which is `bot.py`'s cue
to treat it as something else (a free-text decision, a stray message).

`card_source()` is where an item card's options *and* its one-sentence
description come from: whatever the agent last generated for it
(`dbox/agents/generate.py`, read out of the `generations` table), and only
for an item that has never been through a generation, the
`fallback_options()` placeholder — a single option synthesized straight from
`Item.next`, normalized the same way a real generation's options are.
`dbox/lark/bot.py` and `dbox/lark/push.py` go through the same function, so a
card's buttons, the numbers typed in its reply thread and a pushed card all
refer to the same option list, and `dbox/tui/app.py:options_for()` does the
equivalent for the terminal.

`remember_card()`/`item_of_thread()` index sent item cards (and, via
`dbox/lark/bot.py`, pending-confirmation cards) by message id in the
existing `lark_cards`/`lark_pending` tables (`dbox/db.py`), for the "which
item does this thread belong to" lookup ported from legacy `dbox_lark.py`'s
`item_of_thread()`. `dbox/lark/push.py` reads the same table's `(item_id,
gid)` key to dedupe pushes, which is why a reply card without a generation
behind it is filed under `REPLY_GID` rather than `gid` 0.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from .. import db as db_mod
from ..agents import generate
from ..agents import options as options_mod
from ..store import Store
from . import cards

_PRI_ORDER = {"P0": 0, "P1": 1, "P2": 2}
_TZ = timezone(timedelta(hours=8))


def _now() -> str:
    return datetime.now(_TZ).strftime("%Y-%m-%d %H:%M:%S")


def fallback_options(raw_item: dict[str, Any]) -> list[dict[str, Any]]:
    nxt = raw_item.get("next")
    return options_mod.normalize([{"label": nxt}] if nxt else [])


# `lark_cards.gid` for a card sent *because someone asked for it* (`/dbox D12`,
# a list card's 开 button) while the item had no generation yet. Its options are
# the `fallback_options()` placeholder, which is `gid` 0 — the same slot
# `dbox/lark/push.py` reads as "this item has already been pushed once". Filing
# on-demand replies under their own gid keeps answering a question from
# silencing the push that would have raised the item in the first place.
REPLY_GID = -1


def card_source(
    raw_item: dict[str, Any], conn: sqlite3.Connection | None = None,
) -> tuple[list[dict[str, Any]], str, int]:
    """`(options, 一句话说明, gid)` for this item's card: whatever the agent
    last generated for it, else the `fallback_options()` placeholder with no
    summary and `gid` 0. One function so every Lark surface — a preview, a
    `/dbox <id>` reply, a push — describes the same item the same way; the
    summary used to be read only by `dbox/lark/push.py`, so a previewed card
    led with the item's title where the pushed one led with the agent's
    sentence. `conn` is optional only so a caller without a db handle (a
    preview, a test) still gets a usable card."""
    if conn is not None:
        generated = generate.latest(conn, str(raw_item.get("id") or ""))
        if generated:
            return generated["options"], str(generated["summary"] or ""), int(generated["gid"])
    return fallback_options(raw_item), "", 0


def options_for(raw_item: dict[str, Any], conn: sqlite3.Connection | None = None) -> list[dict[str, Any]]:
    """Just the options of `card_source()`."""
    return card_source(raw_item, conn)[0]


def reply_gid(gid: int) -> int:
    """The `lark_cards.gid` to index an on-demand reply card under: the
    generation it showed, or `REPLY_GID` when it showed the placeholder."""
    return int(gid) or REPLY_GID


def find_item(store: Store, item_id: str) -> dict[str, Any] | None:
    for raw in store.load().get("items", []):
        if raw.get("id") == item_id:
            return raw
    return None


def remember_card(conn: sqlite3.Connection, item_id: str, message_id: str, gid: int = 0) -> None:
    """Indexes a sent card by message id. `gid` is the generation the card's
    options came from (0 when they're the `fallback_options()` placeholder):
    `dbox/lark/push.py` reads `(item_id, gid)` back to tell "already pushed
    these options" from "the agent has since produced new ones"."""
    conn.execute(
        "INSERT OR REPLACE INTO lark_cards (item_id, gid, message_id, sent_at, state) VALUES (?, ?, ?, ?, 'open')",
        (item_id, int(gid), message_id, _now()),
    )
    conn.commit()


def item_of_thread(conn: sqlite3.Connection, root_id: str | None) -> str | None:
    if not root_id:
        return None
    row = conn.execute("SELECT item_id FROM lark_cards WHERE message_id=?", (root_id,)).fetchone()
    if row is None:
        row = conn.execute("SELECT item_id FROM lark_pending WHERE card_mid=?", (root_id,)).fetchone()
    return row["item_id"] if row is not None else None


def _search_text(item: dict[str, Any]) -> str:
    """Same fields the terminal search covers. Ported from legacy `_search_text()`."""
    parts = [item.get("id", ""), item.get("title", ""), item.get("who", ""),
              item.get("context", ""), item.get("next", ""), item.get("kind", "")]
    parts += [str(x) for x in item.get("links") or []]
    for history in item.get("history") or []:
        parts.append(history.get("note", ""))
    return " ".join(p for p in parts if p).lower()


def item_card_and_gid(
    store: Store, item_id: str, conn: sqlite3.Connection | None = None,
    config: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], int] | None:
    """This item's card plus the `gid` its options came from, for a caller that
    then has to `remember_card()` what it sent. `None` when there's no such
    item."""
    raw = find_item(store, item_id)
    if raw is None:
        return None
    options, summary, gid = card_source(raw, conn)
    card = cards.build_item_card(raw, options, summary=summary, jira_base=_jira_base(config))
    return card, gid


def item_card(
    store: Store, item_id: str, conn: sqlite3.Connection | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    found = item_card_and_gid(store, item_id, conn, config)
    return found[0] if found is not None else None


def _jira_base(config: dict[str, Any] | None) -> str:
    return str(((config or {}).get("jira") or {}).get("base_url") or "")


def by_urgency(items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Priority, then due date, then id — the order every Lark surface lists
    items in (`dbox/lark/push.py` included), matching the terminal's."""
    return sorted(items, key=lambda it: (_PRI_ORDER.get(it.get("priority"), 9), it.get("due") or "9999",
                                         str(it.get("id") or "")))


def running_ids(conn: sqlite3.Connection | None) -> set[str]:
    """Items with an agent run in flight. Empty without a db handle — a caller
    that has none (a preview, a test) just sees no 执行中 group."""
    if conn is None:
        return set()
    clause, params = db_mod.in_flight_clause()
    rows = conn.execute(f"SELECT DISTINCT item_id FROM runs WHERE {clause}", params).fetchall()
    return {str(row["item_id"]) for row in rows if row["item_id"]}


def list_groups(
    store: Store, conn: sqlite3.Connection | None = None,
) -> list[tuple[str, list[dict[str, Any]]]]:
    """The three groups of `/dbox list`, in card order. An item with a run in
    flight shows up under 执行中 only (it's neither waiting on me nor on the
    other party right now), which is how the TUI's tabs read too."""
    items = store.load().get("items", [])
    running = running_ids(conn)
    busy = [it for it in items if str(it.get("id")) in running and it.get("status") not in ("done", "archived")]
    mine = [it for it in items if it.get("status") == "todo" and str(it.get("id")) not in running]
    waiting = [it for it in items if it.get("status") == "waiting" and str(it.get("id")) not in running]
    return [(cards.GROUP_MINE, by_urgency(mine)), (cards.GROUP_RUNNING, by_urgency(busy)),
            (cards.GROUP_WAITING, by_urgency(waiting))]


def list_card(store: Store, conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    return cards.build_list_card(list_groups(store, conn))


def search_card(store: Store, query: str) -> dict[str, Any]:
    terms = [t for t in query.lower().split() if t]
    hits = [it for it in store.load().get("items", []) if all(t in _search_text(it) for t in terms)]
    order = {"todo": 0, "waiting": 1, "snoozed": 2, "done": 3, "archived": 4}
    hits.sort(key=lambda it: (order.get(it.get("status"), 9), _PRI_ORDER.get(it.get("priority"), 9), it.get("id", "")))
    return cards.build_search_card(query, hits)


def handle(
    client: Any, message_id: str, text: str, store: Store, *,
    conn: sqlite3.Connection | None = None, config: dict[str, Any] | None = None,
) -> bool:
    """Recognizes `/dbox list`, `/dbox search <词>`, `/dbox D12`; replies to
    `message_id` via `client.reply_card()` and returns `True`. Returns
    `False` without side effects for any other text.

    When `conn` is given (a real bot wires its `dbox/db.py` connection;
    tests pass `None`), a successfully sent item card is remembered via
    `remember_card()` so a later reply in its thread can be routed back to
    the item by `dbox/lark/bot.py`.
    """
    text = (text or "").strip()
    lowered = text.lower()
    if lowered.startswith("/dbox"):
        rest = text[len("/dbox"):].strip()
    else:
        return False

    if rest.lower() == "list":
        client.reply_card(message_id, list_card(store, conn))
        return True

    if rest.lower().startswith("search "):
        query = rest[len("search "):].strip()
        client.reply_card(message_id, search_card(store, query))
        return True

    if rest and rest[0] in "dD" and rest[1:].isdigit():
        item_id = rest.upper()
        found = item_card_and_gid(store, item_id, conn, config)
        if found is None:
            client.reply_text(message_id, f"找不到事项 {item_id}。")
        else:
            card, gid = found
            sent_id, err = client.reply_card(message_id, card)
            if conn is not None and sent_id and not err:
                remember_card(conn, item_id, sent_id, reply_gid(gid))
        return True

    return False

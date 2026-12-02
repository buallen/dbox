"""Dual-channel handling for an item's decision options: a Lark button
click (`card.action.trigger`, `handle_card_action()`) and typing the option
number in the card's reply thread (`handle_thread_text()`) land on the same
underlying `_choose_option()` — policy decides `auto` (run it, patch the
card to "已处理") or `ask` (send a confirm card in the thread, record it in
`lark_pending`); confirming or cancelling that card, again via either a
button or thread text, closes the loop.

A thread reply whose root isn't a card dbox recognizes (`commands.item_of_thread()`
finds nothing) falls through: if it's not a thread reply at all, it's a
top-level private-chat message, handled by `dbox/lark/commands.py`'s
`/dbox list|search|<id>`; anything else is logged as a plain note on the
item rather than guessed at, since this package has no free-text-to-action
interpreter yet (that would be new agent-prompting work, not a wiring gap
in this module).

Options come from `commands.options_for()` (agent-generated when the item
has been through `dbox think`, the `Item.next` placeholder otherwise), or
are synthesized here for the always-present buttons (snooze/note). Closing
is the exception to all of the above: `0 关闭此项` and a thread reply of `0`
both go to `_close_item()`, which archives the item and rewrites the card
to 「已关闭」 without consulting policy — see its docstring.
Whether a `reply` may go out unseen is `dbox/policy.py`'s call, with the
whitelist resolved from `contacts.whitelist` against the item
(`policy.option_contact_whitelisted()`): with nothing configured nobody is
whitelisted, so under the balanced policy every generated reply routes
through a confirmation card.

`channels` (`dbox/notify/base.py`) is how a reply actually leaves — `serve()`
passes the Lark one, so confirming a reply option here sends it. `handlers`
(same shape as `dbox/agents/execute.py`'s `Handler` dict: action type ->
callable) overrides that per call and is what tests inject instead of a
channel. Either way the failure path is execute.py's documented one: a
`reply` with nowhere to go, or any action type nothing handles, raises out
of `run_option_actions()`, and `_choose_option`/`_confirm` turn it into an
error reply (and a `failed` pending state) rather than a crashed listener.
"""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Sequence

from .. import policy as policy_mod
from ..agents import execute as execute_mod
from ..notify import base as notify_base
from ..store import Store
from . import cards, commands

_TZ = timezone(timedelta(hours=8))
PENDING_TTL_SECONDS = 60 * 60

OptionsForItem = Callable[[dict[str, Any]], list[dict[str, Any]]]


def _now() -> str:
    return datetime.now(_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _label(option: dict[str, Any]) -> str:
    return str(option.get("title") or option.get("label") or "")


def _run_policy(
    store: Store, config: dict[str, Any] | None, item_id: str, option: dict[str, Any],
    handlers: dict[str, Callable] | None, raw_item: dict[str, Any] | None = None,
) -> dict[str, Any]:
    policy_name = (config or {}).get("policy", "balanced")
    # `ACTOR_USER`: reaching here means the person tapped this option on a
    # card (or named it in the thread), so a `next` it sets is their own
    # decision, not the agent's — see `execute.py`'s `next_by` note.
    return execute_mod.execute_option(
        store, item_id, option, policy=policy_name, config=config, handlers=handlers,
        contact_whitelisted=policy_mod.option_contact_whitelisted(option, raw_item=raw_item, config=config),
        actor=execute_mod.ACTOR_USER,
    )


def mark_pending(conn: sqlite3.Connection, item_id: str, option: dict[str, Any]) -> int:
    """Opens a pending-confirmation record for `option` and supersedes any
    older open one on the same item. Public because `dbox/notify/lark.py`
    pushes confirmation cards too (from `dbox autopilot`), and its cards have
    to be confirmable through the very same `lark_pending` row this module's
    buttons and thread text look up."""
    conn.execute(
        'UPDATE lark_pending SET state="superseded" WHERE state="open" AND item_id=?', (item_id,),
    )
    cur = conn.execute(
        "INSERT INTO lark_pending (item_id, card_mid, options_json, created_at) VALUES (?, '', ?, ?)",
        (item_id, json.dumps([option], ensure_ascii=False), time.time()),
    )
    conn.commit()
    return cur.lastrowid


def set_card_mid(conn: sqlite3.Connection, pending_id: int, message_id: str) -> None:
    conn.execute("UPDATE lark_pending SET card_mid=? WHERE id=?", (message_id, pending_id))
    conn.commit()


def close_pending(conn: sqlite3.Connection, pending_id: int, state: str) -> None:
    conn.execute("UPDATE lark_pending SET state=? WHERE id=?", (state, pending_id))
    conn.commit()


def _get_pending(conn: sqlite3.Connection, pending_id: int) -> sqlite3.Row | None:
    row = conn.execute("SELECT * FROM lark_pending WHERE id=? AND state='open'", (pending_id,)).fetchone()
    if row is None or time.time() - row["created_at"] > PENDING_TTL_SECONDS:
        return None
    return row


def _latest_open_pending(conn: sqlite3.Connection, item_id: str) -> sqlite3.Row | None:
    row = conn.execute(
        "SELECT * FROM lark_pending WHERE item_id=? AND state='open' ORDER BY id DESC LIMIT 1", (item_id,),
    ).fetchone()
    if row is None or time.time() - row["created_at"] > PENDING_TTL_SECONDS:
        return None
    return row


def _handlers(
    raw_item: dict[str, Any] | None, handlers: dict[str, Callable] | None, channels: Sequence[Any],
) -> dict[str, Callable] | None:
    """An explicit `handlers` dict always wins (that's how a test injects a
    fake sender); otherwise they're built from `channels` for this item —
    which is what `serve()` does, so a `reply` the user confirms on a card
    actually goes out through `dbox/notify/lark.py`."""
    if handlers is not None or raw_item is None:
        return handlers
    return notify_base.handlers_for(raw_item, channels=channels)


def _choose_option(
    client: Any, conn: sqlite3.Connection, store: Store, config: dict[str, Any] | None,
    item_id: str, option: dict[str, Any], card_message_id: str,
    *, handlers: dict[str, Callable] | None = None, channels: Sequence[Any] = (),
) -> None:
    # Checked before `_run_policy()` (which may run the actions right away for
    # `auto`) rather than after — `execute_mod.run_option_actions()` raises on
    # an unknown item_id instead of returning a result to branch on.
    raw = commands.find_item(store, item_id)
    if raw is None:
        client.reply_text(card_message_id, f"事项 {item_id} 不存在。", thread=True)
        return
    try:
        result = _run_policy(store, config, item_id, option, _handlers(raw, handlers, channels), raw)
    except ValueError as exc:  # a reply that couldn't be sent, or an action nothing handles
        client.reply_text(card_message_id, f"执行出错：{exc}", thread=True)
        return
    if result["decision"] == "auto":
        client.patch_card(card_message_id, cards.build_handled_card(raw, option, result["results"]))
        return
    if result["reason"] == execute_mod.NO_ACTIONS_REASON:
        client.reply_text(card_message_id, f"「{_label(option)}」还没有可执行的具体动作，先在终端处理或等 agent 给出完整方案。", thread=True)
        return
    pending_id = mark_pending(conn, item_id, option)
    confirm = cards.build_confirm_card(raw, option, result["reason"], pending_id)
    mid, err = client.reply_card(card_message_id, confirm, thread=True)
    if not err and mid:
        set_card_mid(conn, pending_id, mid)


def _confirm(
    client: Any, conn: sqlite3.Connection, store: Store, row: sqlite3.Row, card_message_id: str,
    *, handlers: dict[str, Callable] | None = None, channels: Sequence[Any] = (),
) -> None:
    item_id = row["item_id"]
    options = json.loads(row["options_json"])
    option = options[0] if options else {}
    raw = commands.find_item(store, item_id)
    try:
        results = execute_mod.run_option_actions(
            store, item_id, option, handlers=_handlers(raw, handlers, channels), actor=execute_mod.ACTOR_USER)
    except ValueError as exc:
        close_pending(conn, row["id"], "failed")
        client.reply_text(card_message_id, f"执行出错：{exc}", thread=True)
        return
    close_pending(conn, row["id"], "done")
    if raw is not None:
        client.patch_card(card_message_id, cards.build_handled_card(raw, option, results))


CLOSE_OPTION: dict[str, Any] = {"title": "关闭此项", "actions": [{"type": "status", "to": "archived"}]}


def _close_item(client: Any, store: Store, item_id: str, card_message_id: str) -> None:
    """Closes the item straight away and turns the card into "已关闭".

    Deliberately *not* routed through `_choose_option()`/policy, unlike every
    other choice on the card: `0 关闭此项` is the one answer that must cost
    nothing to give. Asking someone to confirm that they want to stop being
    bothered about something is the exact failure this box exists to avoid,
    and a `conservative` policy (or a low-confidence generation) would
    otherwise be able to put a confirmation card in front of it.
    """
    raw = commands.find_item(store, item_id)
    if raw is None:
        client.reply_text(card_message_id, f"事项 {item_id} 不存在。", thread=True)
        return
    try:
        execute_mod.run_option_actions(store, item_id, CLOSE_OPTION, actor=execute_mod.ACTOR_USER)
    except ValueError as exc:
        client.reply_text(card_message_id, f"关闭出错：{exc}", thread=True)
        return
    client.patch_card(card_message_id, cards.build_closed_card(raw))


def _cancel(client: Any, conn: sqlite3.Connection, store: Store, row: sqlite3.Row, card_message_id: str) -> None:
    close_pending(conn, row["id"], "cancelled")
    raw = commands.find_item(store, row["item_id"])
    if raw is not None:
        client.patch_card(card_message_id, cards.build_cancelled_card(raw))


def handle_card_action(
    value: dict[str, Any], card_message_id: str, *,
    client: Any, conn: sqlite3.Connection, store: Store, config: dict[str, Any] | None = None,
    options_for_item: OptionsForItem | None = None, handlers: dict[str, Callable] | None = None,
    channels: Sequence[Any] = (),
) -> None:
    """`value` is the button's `value` payload (see `dbox/lark/cards.py`),
    `card_message_id` the card's own message id (`open_message_id` on a
    real `card.action.trigger` event)."""
    options_for_item = options_for_item or (lambda raw: commands.options_for(raw, conn))
    action = value.get("dbox_action")
    item_id = value.get("item", "")

    if action == "option":
        raw = commands.find_item(store, item_id)
        if raw is None:
            client.reply_text(card_message_id, f"事项 {item_id} 不存在。", thread=True)
            return
        options = options_for_item(raw)
        index = int(value.get("index", 0))
        if index >= len(options):
            client.reply_text(card_message_id, f"{item_id} 的选项只有 {len(options)} 个。", thread=True)
            return
        _choose_option(client, conn, store, config, item_id, options[index], card_message_id,
                       handlers=handlers, channels=channels)
        return

    if action == "open":
        # The per-row button on a `/dbox list` / `/dbox search` card: answer in
        # that card's thread with the item's own card, and index it so numbers
        # typed under it route back to this item (`commands.item_of_thread()`).
        found = commands.item_card_and_gid(store, item_id, conn, config)
        if found is None:
            client.reply_text(card_message_id, f"事项 {item_id} 不存在。", thread=True)
            return
        card, gid = found
        sent_id, err = client.reply_card(card_message_id, card, thread=True)
        if sent_id and not err:
            commands.remember_card(conn, item_id, sent_id, commands.reply_gid(gid))
        return

    if action == "close":
        _close_item(client, store, item_id, card_message_id)
        return

    if action == "snooze":
        _choose_option(
            client, conn, store, config, item_id,
            {"title": "稍后", "actions": [{"type": "snooze", "text": ""}]}, card_message_id,
            handlers=handlers, channels=channels,
        )
        return

    if action == "more":
        raw = commands.find_item(store, item_id)
        options = options_for_item(raw) if raw is not None else []
        rest = options[cards.MAX_RENDERED_OPTIONS:]
        if not rest:
            client.reply_text(card_message_id, "没有更多选项了。", thread=True)
            return
        lines = [f"{i + cards.MAX_RENDERED_OPTIONS + 1}. {_label(o)}" for i, o in enumerate(rest)]
        client.reply_text(card_message_id, "更多选项：\n" + "\n".join(lines) + "\n\n回复对应数字选它。", thread=True)
        return

    if action == "confirm":
        row = _get_pending(conn, int(value.get("pending", 0)))
        if row is None:
            client.reply_text(card_message_id, "没有待确认的动作（或已超时）。", thread=True)
            return
        _confirm(client, conn, store, row, card_message_id, handlers=handlers, channels=channels)
        return

    if action == "cancel":
        row = _get_pending(conn, int(value.get("pending", 0)))
        if row is None:
            client.reply_text(card_message_id, "没有待确认的动作。", thread=True)
            return
        _cancel(client, conn, store, row, card_message_id)


def handle_thread_text(
    client: Any, conn: sqlite3.Connection, store: Store, config: dict[str, Any] | None,
    message_id: str, root_id: str | None, text: str,
    *, options_for_item: OptionsForItem | None = None, handlers: dict[str, Callable] | None = None,
    channels: Sequence[Any] = (),
) -> bool:
    """Returns whether the text was recognized and handled."""
    options_for_item = options_for_item or (lambda raw: commands.options_for(raw, conn))
    text = (text or "").strip()

    if not root_id:
        return commands.handle(client, message_id, text, store, conn=conn, config=config)

    item_id = commands.item_of_thread(conn, root_id)
    if item_id is None:
        client.reply_text(message_id, "找不到这条消息对应的事项，回主聊天用「/dbox D编号」重新拿卡片。", thread=True)
        return True

    if text in ("确认",) or (text.startswith("确认") and text[2:].strip().isdigit()):
        row = _latest_open_pending(conn, item_id)
        if row is None:
            client.reply_text(root_id, "没有待确认的动作（确认卡 1 小时内有效）。", thread=True)
            return True
        _confirm(client, conn, store, row, root_id, handlers=handlers, channels=channels)
        return True

    if text in ("取消", "算了"):
        row = _latest_open_pending(conn, item_id)
        if row is None:
            client.reply_text(root_id, "没有待确认的动作。", thread=True)
            return True
        _cancel(client, conn, store, row, root_id)
        return True

    if text == cards.CLOSE_NUMBER:
        # The number the card's footer promises always closes the item, before
        # the option branch below can read it as "option 0" (it isn't one —
        # options are numbered from 1).
        _close_item(client, store, item_id, root_id)
        return True

    if text.isdigit():
        raw = commands.find_item(store, item_id)
        if raw is None:
            client.reply_text(message_id, f"事项 {item_id} 不存在。", thread=True)
            return True
        options = options_for_item(raw)
        index = int(text) - 1
        if index < 0 or index >= len(options):
            client.reply_text(root_id, f"{item_id} 的选项只有 {len(options)} 个。", thread=True)
            return True
        _choose_option(client, conn, store, config, item_id, options[index], root_id,
                       handlers=handlers, channels=channels)
        return True

    note_option = {"title": "记录留言", "actions": [{"type": "note", "text": f"我（Lark）：{text}"}]}
    _choose_option(client, conn, store, config, item_id, note_option, root_id,
                   handlers=handlers, channels=channels)
    return True


def serve(config: dict[str, Any], data_dir: Any) -> int:
    """`dbox lark serve`: the long-lived listener. Not covered by unit
    tests — `dbox/lark/client.py:listen()` lazily imports the optional
    `lark-oapi` dependency, and this just wires its callback to the two
    handlers above."""
    from .. import db as db_mod
    from ..notify import lark as notify_lark
    from . import client as client_mod

    conn = db_mod.connect(data_dir)
    store = Store(data_dir)
    bot_client = client_mod.LarkClient(config)
    channels = notify_lark.channels_from_config(bot_client)

    def on_event(event: Any) -> None:
        message = event.event.message
        sender = event.event.sender
        text = ""
        if message.message_type == "text":
            try:
                text = json.loads(message.content).get("text", "")
            except ValueError:
                text = ""
        handle_thread_text(bot_client, conn, store, config, message.message_id, message.root_id or None, text,
                           channels=channels)
        del sender  # only the user's own bot talks to this listener; no multi-user filtering yet

    client_mod.listen(config, on_event)
    return 0

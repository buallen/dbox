"""The Lark implementations of `dbox/notify/base.py`'s two interfaces:
`LarkChannel` delivers a `reply` action into the conversation the item is
watching, `LarkNotifier` pushes a confirmation card to the box's owner for
an option policy wouldn't run unattended.

Both take an already-built `dbox/lark/client.py:LarkClient`, so a test can
pass a fake with the same three methods (`reply_text`, `send_card`,
`patch_card`) and nothing touches the network.

The pending-confirmation bookkeeping (`lark_pending`) is
`dbox/lark/bot.py`'s — reused here rather than duplicated, so a card this
module pushes is confirmable by exactly the same button and thread-text
paths as one the bot sent itself.
"""
from __future__ import annotations

from typing import Any

from ..lark import bot as bot_mod
from ..lark import cards as cards_mod
from . import base


class LarkChannel:
    """Replies through the dbox app (not as the user — see `dbox/notify/base.py`).

    A thread target gets `reply_in_thread`, a chat target a plain reply to
    the other party's last message, which Lark renders as a quote of it.
    """

    name = "lark"

    def __init__(self, client: Any) -> None:
        self._client = client

    def handles(self, target: base.ReplyTarget) -> bool:
        return target.kind in (base.LARK_THREAD, base.LARK_CHAT) and bool(target.message_id)

    def send_reply(self, target: base.ReplyTarget, text: str) -> str:
        error = self._client.reply_text(target.message_id, text, target.thread)
        if error:
            raise base.SendError(f"Lark 发送失败：{error}")
        where = target.label or target.kind
        return f"已回复 {where}：{base.preview(text)}"


class LarkNotifier:
    """Pushes a confirmation card to `lark.user_id` and records it in
    `lark_pending`, so tapping 确认 on it (or replying 确认 in its thread)
    runs the option through `dbox/lark/bot.py`'s existing confirm path."""

    name = "lark"

    def __init__(self, client: Any, conn: Any, config: dict[str, Any] | None = None) -> None:
        self._client = client
        self._conn = conn
        self._user_id = str(((config or {}).get("lark") or {}).get("user_id") or "")

    def push_confirm(self, raw_item: dict[str, Any], option: dict[str, Any], reason: str) -> str:
        if not self._user_id:
            raise base.SendError("lark.user_id 没配，不知道该把确认卡推给谁")
        item_id = str(raw_item.get("id") or "")
        pending_id = bot_mod.mark_pending(self._conn, item_id, option)
        card = cards_mod.build_confirm_card(raw_item, option, reason, pending_id)
        message_id, error = self._client.send_card(self._user_id, card)
        if error or not message_id:
            bot_mod.close_pending(self._conn, pending_id, "failed")
            raise base.SendError(f"确认卡推送失败：{error or '没有返回 message_id'}")
        bot_mod.set_card_mid(self._conn, pending_id, message_id)
        return str(message_id)


def channels_from_config(client: Any) -> list[base.Channel]:
    """The channel list for a configured Lark bot — one entry today, a list
    because `dbox/notify/base.py:pick_channel()` walks it in order."""
    return [LarkChannel(client)]

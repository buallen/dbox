"""Where an action that leaves the box actually goes out.

`dbox/agents/execute.py` applies store-only actions itself (status/note/
next/snooze/priority/due) and hands every other action type to a handler
the caller supplies. This module is where the `reply` handler comes from:
it works out *where* a reply should go from the item's own `watch_state`
(ported from legacy `dbox_tui.py:reply_target()`) and gives the text to the
first channel that can reach that target.

`Channel` is a protocol rather than a base class, and the only
implementation here is `DryRunChannel`; the Lark one lives in
`dbox/notify/lark.py`. Slack/Telegram are out of scope for this package,
but this interface is the seam they'd plug into.

Two deliberate choices:

- A reply is sent by *dbox's own bot*, not by impersonating the user. The
  legacy script replied as Kan through `lark-cli ... --as user`; this
  package has no user-identity sending path at all (the Lark channel posts
  through the app token from `dbox/lark/client.py`), so a reply shows up in
  the conversation as the bot's message.
- `SendError` subclasses `ValueError` so the handler contract stays exactly
  what `dbox/agents/execute.py` documents — one exception type that every
  existing `except ValueError` around `run_option_actions()`
  (`dbox/lark/bot.py:_confirm`, `dbox/agents/autopilot.py`) already turns
  into a reported failure instead of a crashed listener.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Protocol, Sequence

LARK_THREAD = "lark_thread"
LARK_CHAT = "lark_chat"
MAIL_THREAD = "mail_thread"

# Which conversation to prefer when an item watches several. A thread is the
# most specific place to answer; a chat is the next best; mail last, because
# replying there needs the mail API rather than the IM one (no channel in
# this package handles it yet, so such an item reports "no channel" instead
# of quietly answering somewhere else).
REPLY_TARGET_PRIORITY = (LARK_THREAD, LARK_CHAT, MAIL_THREAD)

PREVIEW_CHARS = 40


@dataclass(frozen=True)
class ReplyTarget:
    """One place a `reply` action could be sent.

    `message_id` is the message to reply to: the latest message in a thread,
    or the other party's latest message in a chat (replying to that one is
    what makes the answer land as a quote of what it answers). `thread` says
    whether the reply should stay inside the thread.
    """

    kind: str
    message_id: str
    thread: bool
    label: str = ""
    quote: str = ""


class SendError(ValueError):
    """A reply could not be sent (no target, no channel, or the channel failed)."""


class Channel(Protocol):
    """Anything that can deliver a reply to a `ReplyTarget`."""

    name: str

    def handles(self, target: ReplyTarget) -> bool:
        """Whether this channel can reach `target` at all."""

    def send_reply(self, target: ReplyTarget, text: str) -> str:
        """Sends, and returns one line describing what happened (it ends up in
        the item's history via `execute.run_option_actions()`). Raises
        `SendError` on failure."""


class Notifier(Protocol):
    """Pushes an "I need your decision on this" message out of band.

    Separate from `Channel`: a channel answers someone else in *their*
    conversation, a notifier talks to the box's owner. `dbox/notify/lark.py`
    implements it with a Lark confirmation card; `dbox/agents/autopilot.py`
    calls it for every option that policy routed to `ask`, and runs without
    one when nothing is configured.
    """

    def push_confirm(self, raw_item: dict[str, Any], option: dict[str, Any], reason: str) -> str:
        """Pushes the confirmation request, returning an id/description of what
        was sent. Raises `SendError` if it couldn't be delivered."""


class DryRunChannel:
    """Accepts every target and sends nothing, recording what it was asked to
    send. `dbox autopilot --once --dry-run` uses it so a round can be planned
    end to end — including options whose first action is a reply — without
    anything leaving the machine."""

    name = "dry-run"

    def __init__(self) -> None:
        self.sent: list[tuple[ReplyTarget, str]] = []

    def handles(self, target: ReplyTarget) -> bool:  # noqa: ARG002 - accepts anything on purpose
        return True

    def send_reply(self, target: ReplyTarget, text: str) -> str:
        self.sent.append((target, text))
        return f"（dry-run）本该回复 {target.label or target.kind}：{preview(text)}"


def preview(text: str, limit: int = PREVIEW_CHARS) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _newest_time(recent: list[dict[str, Any]]) -> str:
    """Sort key for picking between two watches of the same type: the last
    message's timestamp. Each watcher produces its own time format (Lark ms
    epoch, mail `internal_date`), both fixed-width digit strings, so a string
    compare is only ever made within one watch type."""
    return str(recent[-1].get("time") or "") if recent else ""


def resolve_reply_target(raw_item: dict[str, Any]) -> ReplyTarget | None:
    """The conversation a reply to this item should go to, or `None` when it
    has none — an item watching only a Jira ticket or a PR has nowhere to
    answer, and neither does one whose Lark watch has never been refreshed
    (no `recent` messages yet, so no message id to reply to).

    Ported from legacy `dbox_tui.py:reply_target()`, which keyed off a `kind`
    field the watcher layer no longer carries; the watch type now comes from
    the `watch_state` key `dbox/refresh.py` writes (`"<type>:<key>"`).
    """
    best: dict[str, tuple[str, ReplyTarget]] = {}
    for key, state in (raw_item.get("watch_state") or {}).items():
        if not isinstance(state, dict) or state.get("error"):
            continue
        kind = str(key).split(":", 1)[0]
        if kind not in REPLY_TARGET_PRIORITY:
            continue
        recent = [m for m in (state.get("recent") or []) if isinstance(m, dict) and m.get("id")]
        if not recent:
            continue
        label = str(state.get("label") or kind)
        if kind == LARK_THREAD:
            target = ReplyTarget(kind=kind, message_id=str(recent[-1]["id"]), thread=True, label=label)
        else:
            others = [m for m in recent if not m.get("mine")]
            if not others:
                continue
            last = others[-1]
            target = ReplyTarget(
                kind=kind, message_id=str(last["id"]), thread=False, label=label,
                quote=f"{last.get('who', '')}：{preview(str(last.get('text') or ''))}",
            )
        stamp = _newest_time(recent)
        if kind not in best or stamp > best[kind][0]:
            best[kind] = (stamp, target)

    for kind in REPLY_TARGET_PRIORITY:
        if kind in best:
            return best[kind][1]
    return None


def pick_channel(target: ReplyTarget, channels: Sequence[Channel]) -> Channel | None:
    for channel in channels:
        if channel.handles(target):
            return channel
    return None


def can_reply(raw_item: dict[str, Any], *, channels: Sequence[Channel] = ()) -> tuple[bool, str]:
    """Whether a `reply` action on this item could be delivered right now, and
    if not, why — checked *before* executing so an option that can't be sent
    is reported as "needs you" rather than attempted and failed.
    `dbox/agents/autopilot.py` is the caller.
    """
    target = resolve_reply_target(raw_item)
    if target is None:
        return False, "这件事没有可回复的会话（watch 里没有 Lark 话题/会话，或还没刷新过）"
    if pick_channel(target, channels) is None:
        return False, f"没有能发到「{target.label or target.kind}」的通道（{target.kind}）"
    return True, ""


def make_reply_handler(
    raw_item: dict[str, Any], *, channels: Sequence[Channel] = ()
) -> Callable[[dict[str, Any]], str]:
    """An `execute.Handler` for `reply` actions on this one item.

    Bound to `raw_item` rather than looking the item up itself: handlers run
    inside `Store.locked()`, and that lock is not re-entrant, so a handler
    must never touch the store. Every caller already has the item in hand
    before it decides to execute anything.
    """

    def handler(action: dict[str, Any]) -> str:
        text = str(action.get("text") or "").strip()
        if not text:
            raise SendError("reply 动作没有正文，不发")
        target = resolve_reply_target(raw_item)
        if target is None:
            raise SendError("这件事没有可回复的会话（watch 里没有 Lark 话题/会话，或还没刷新过）")
        channel = pick_channel(target, channels)
        if channel is None:
            raise SendError(f"没有能发到「{target.label or target.kind}」的通道（{target.kind}）")
        detail = channel.send_reply(target, text)
        return detail or f"已回复 {target.label or target.kind}：{preview(text)}"

    return handler


def handlers_for(
    raw_item: dict[str, Any], *, channels: Sequence[Channel] = ()
) -> dict[str, Callable[[dict[str, Any]], str]]:
    """The `handlers` dict `dbox/agents/execute.py` takes, for this item.

    Only `reply` is in it. `shell` deliberately is not: `dbox/policy.py`
    always routes it to the user, and this package proposes shell commands
    rather than running them — so even a confirmed `shell` option fails with
    "没有注册 'shell' 动作的处理器" instead of executing unattended-written
    commands. Same for `run` (dispatching an agent run is `dbox run`'s job).
    """
    return {"reply": make_reply_handler(raw_item, channels=channels)}

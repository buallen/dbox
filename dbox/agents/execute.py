"""Wires a normalized option (`dbox/agents/options.py`) to the autonomy
policy (`dbox/policy.py`) and actually runs it.

`auto` runs every action in the option immediately — store mutations
(status/note/next/snooze/priority/due) are applied directly, anything else
goes to the handler the caller supplies for that action type
(`dbox/notify/base.py:handlers_for()` builds the `reply` one; `shell` and
`run` have none on purpose, see there) — and appends
an "agent 已做：..." line to the item's history. `ask` runs nothing and
marks the option pending confirmation on the item instead (`pending_confirm`,
round-trips through `Item.extra` since it isn't a dataclass field), for the
TUI's pending tag (`dbox/tui/app.py`) and — once `dbox/lark` exists — a
Lark confirmation card to pick up. An option with several actions is
decided and executed as a whole: if any single action needs confirmation,
none of them run, so the user is never shown a partially-applied option.

A `next` action also records *who* the new "下一步" came from, in `next_by`
(`ACTOR_AGENT` / `ACTOR_USER`). This module is the only writer of that
field, and `dbox/agents/generate.py:basis()` is its only reader: a `next`
the agent wrote by itself must not count as new activity, or the agent's
own output would re-trigger generation for the same situation forever.
Anything added later that lets a person edit `next` directly has to set
`next_by` too, otherwise a stale `ACTOR_AGENT` would hide that edit.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .. import policy as autonomy_policy
from ..store import Store

_TZ = timezone(timedelta(hours=8))

STORE_ACTION_TYPES = {"status", "note", "next", "snooze", "priority", "due"}
NO_ACTIONS_REASON = "选项没有可执行的动作"

# `next_by` values — who authored the item's current "下一步".
# `ACTOR_AGENT`: the agent decided it on its own (policy said `auto`).
# `ACTOR_USER`: the person picked or confirmed the option it came from, so it
# counts as their own decision in `generate.basis()`, exactly like a `next`
# they typed in themselves.
ACTOR_AGENT = "agent"
ACTOR_USER = "user"

Handler = Callable[[dict[str, Any]], str]


def _now() -> str:
    return datetime.now(_TZ).strftime("%Y-%m-%d %H:%M")


def _find_item(data: dict[str, Any], item_id: str) -> dict[str, Any] | None:
    for raw in data.get("items", []):
        if raw.get("id") == item_id:
            return raw
    return None


def _apply_store_action(raw: dict[str, Any], action: dict[str, Any], *, actor: str) -> str:
    t = action.get("type")
    if t == "status":
        raw["status"] = action.get("to")
        return f"状态改为 {action.get('to')}"
    if t == "note":
        return str(action.get("text") or "")
    if t == "next":
        raw["next"] = action.get("text") or ""
        raw["next_by"] = actor
        return f"下一步改为 {action.get('text') or ''}"
    if t == "snooze":
        raw["status"] = "snoozed"
        return f"暂缓至 {action.get('text') or ''}"
    if t == "priority":
        raw["priority"] = action.get("to")
        return f"优先级改为 {action.get('to')}"
    if t == "due":
        raw["due"] = action.get("text")
        return f"截止日改为 {action.get('text')}"
    raise ValueError(f"'{t}' is not a store action type")


def run_option_actions(
    store: Store,
    item_id: str,
    option: dict[str, Any],
    *,
    handlers: dict[str, Handler] | None = None,
    actor: str = ACTOR_AGENT,
) -> list[str]:
    """Applies every action in `option` unconditionally — no policy check —
    and appends an "agent 已做：..." history note. This is the primitive
    `execute_option` calls once policy says `auto`; it's also what
    `dbox/lark/bot.py` calls directly once the user has explicitly confirmed a
    pending option via a Lark button or "确认" reply, since at that point
    policy has already been satisfied by the human and there's nothing
    left to gate.

    `actor` is who this execution is on behalf of; it ends up in `next_by`
    when the option carries a `next` action. Callers acting on an explicit
    human choice (every `dbox/lark/bot.py` path) pass `ACTOR_USER`; the
    default `ACTOR_AGENT` is the unattended case.
    """
    handlers = handlers or {}
    label = str(option.get("title") or option.get("label") or "")
    results: list[str] = []
    with store.locked():
        data = store.load(force=True)
        raw = _find_item(data, item_id)
        if raw is None:
            raise ValueError(f"事项 {item_id} 不存在")
        for action in option.get("actions") or []:
            t = action.get("type")
            if t in STORE_ACTION_TYPES:
                result = _apply_store_action(raw, action, actor=actor)
            else:
                handler = handlers.get(t)
                if handler is None:
                    raise ValueError(f"没有注册 '{t}' 动作的处理器，这一项没有执行")
                result = handler(action)
            results.append(result)
        note = f"agent 已做：{label}" + (f"（{'；'.join(r for r in results if r)}）" if any(results) else "")
        raw.setdefault("history", []).append({"at": _now(), "by": "agent", "note": note})
        raw["changed_at"] = _now()
        raw.pop("pending_confirm", None)
        store.save(data)
    return results


def decide_option(
    option: dict[str, Any],
    *,
    policy: str = "balanced",
    contact_whitelisted: bool = False,
    confidence: float | None = None,
    item_id: str | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """`{"decision": "auto" | "ask", "reason": str}` for a whole option, with
    no side effects at all — the policy half of `execute_option()`, split out
    so `dbox/agents/autopilot.py --dry-run` can report what a round *would*
    do through exactly the same code path that would have done it.

    An option is decided as a whole: if any one of its actions needs
    confirmation, the option does, so the user is never shown a
    partially-applied option.
    """
    actions = option.get("actions") or []
    if not actions:
        # The fallback/manual option ({"title": "自己输入决策"}, no actions) has
        # nothing to decide or defer — there's no proposal to mark pending.
        return {"decision": "ask", "reason": NO_ACTIONS_REASON}

    conf = confidence if confidence is not None else _confidence_of(option)
    decisions = [
        autonomy_policy.decide(
            action,
            policy=policy,
            contact_whitelisted=contact_whitelisted,
            confidence=conf,
            item_id=item_id,
            config=config,
        )
        for action in actions
    ]
    asks = [d for d in decisions if d["decision"] == "ask"]
    if asks:
        return {"decision": "ask", "reason": asks[0]["reason"]}
    return {"decision": "auto", "reason": decisions[0]["reason"]}


def execute_option(
    store: Store,
    item_id: str,
    option: dict[str, Any],
    *,
    handlers: dict[str, Handler] | None = None,
    policy: str = "balanced",
    contact_whitelisted: bool = False,
    confidence: float | None = None,
    config: dict[str, Any] | None = None,
    actor: str = ACTOR_AGENT,
) -> dict[str, Any]:
    """Returns `{"decision": "auto" | "ask", "reason": str, "results": [str, ...]}`.

    `results` is one string per action, in order, describing what ran —
    only populated when `decision == "auto"`. `actor` is passed through to
    `run_option_actions()` for `next_by`.
    """
    decision = decide_option(
        option, policy=policy, contact_whitelisted=contact_whitelisted,
        confidence=confidence, item_id=item_id, config=config,
    )
    if decision["decision"] == "ask":
        if decision["reason"] != NO_ACTIONS_REASON:
            _mark_pending(store, item_id, option, decision["reason"])
        return {**decision, "results": []}

    results = run_option_actions(store, item_id, option, handlers=handlers, actor=actor)
    return {**decision, "results": results}


def _confidence_of(option: dict[str, Any]) -> float:
    try:
        return float(option.get("confidence", 1.0))
    except (TypeError, ValueError):
        return 1.0


def _mark_pending(store: Store, item_id: str, option: dict[str, Any], reason: str) -> None:
    with store.locked():
        data = store.load(force=True)
        raw = _find_item(data, item_id)
        if raw is None:
            return
        raw["pending_confirm"] = {
            "title": option.get("title") or option.get("label") or "",
            "reason": reason,
            "actions": option.get("actions") or [],
            "at": _now(),
        }
        raw["changed_at"] = _now()
        store.save(data)

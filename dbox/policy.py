"""Autonomy policy: decide whether a proposed agent action can run
unattended (`auto`) or needs the user's confirmation first (`ask`).

Three tiers, least to most autonomous: conservative < balanced < aggressive.
Some checks (hard-blocked action types, low confidence, a first-time date/
money commitment) override the tier regardless of which one is in effect.
"""
from __future__ import annotations

import re
from typing import Any

# Irreversible or externally-visible actions that always need a human,
# no matter the policy tier.
ALWAYS_ASK_TYPES = {"shell", "delete"}

# Internal bookkeeping actions that never leave the box and are always
# reversible, so they run unattended under every policy tier.
LOW_RISK_TYPES = {"status", "note", "next", "snooze", "priority", "due"}

_DATE_RE = re.compile(r"\b\d{1,2}[-/]\d{1,2}\b")
_MONEY_RE = re.compile(r"[¥$€]\s*\d|\d+\s*(元|usd|rmb)", re.IGNORECASE)

# How several people in one item's `who` field are separated.
_NAME_SPLIT = re.compile(r"[、,，/;；]|\s+and\s+|&")


def _has_commitment(text: str) -> bool:
    return bool(_DATE_RE.search(text) or _MONEY_RE.search(text))


def _whitelist(config: dict[str, Any] | None) -> set[str]:
    raw = ((config or {}).get("contacts") or {}).get("whitelist") or []
    return {str(x).strip().lower() for x in raw if str(x).strip()}


def contact_whitelisted(
    action: dict[str, Any], *, raw_item: dict[str, Any] | None = None, config: dict[str, Any] | None = None
) -> bool:
    """Resolves `decide()`'s `contact_whitelisted` input from config
    (`contacts.whitelist`) instead of making every caller pass a bare bool.

    Matched against the action's own `to` when it has one, otherwise against
    the item's `who` field. With several people in `who` ("甲、乙"), *all* of
    them must be whitelisted: a reply goes into a conversation everyone named
    there can read, so one unlisted person is enough to want a human look.
    An empty whitelist means nobody is whitelisted (the safe default — a
    fresh install never auto-sends under the balanced policy).
    """
    entries = _whitelist(config)
    if not entries:
        return False
    to = str((action or {}).get("to") or "").strip().lower()
    if to:
        return to in entries
    names = [n.strip().lower() for n in _NAME_SPLIT.split(str((raw_item or {}).get("who") or "")) if n.strip()]
    return bool(names) and all(name in entries for name in names)


def option_contact_whitelisted(
    option: dict[str, Any], *, raw_item: dict[str, Any] | None = None, config: dict[str, Any] | None = None
) -> bool:
    """`contact_whitelisted()` across every `reply` action in one option.

    `execute_option()` takes a single flag for the whole option, so a
    multi-action option is only treated as whitelisted when every reply in it
    is. Returns `False` for an option with no reply at all, where the flag has
    no effect on the outcome anyway.
    """
    replies = [a for a in (option.get("actions") or []) if isinstance(a, dict) and a.get("type") == "reply"]
    if not replies:
        return False
    return all(contact_whitelisted(a, raw_item=raw_item, config=config) for a in replies)


def _effective_policy(policy: str, item_id: str | None, config: dict[str, Any] | None) -> str:
    if item_id and config:
        override = config.get("items", {}).get(item_id, {}).get("policy")
        if override:
            return override
    return policy


def decide(
    action: dict[str, Any],
    *,
    policy: str = "balanced",
    contact_whitelisted: bool = False,
    confidence: float = 1.0,
    threshold: float = 0.6,
    item_id: str | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Returns `{"decision": "auto" | "ask", "reason": str}`."""
    policy = _effective_policy(policy, item_id, config)
    action_type = action.get("type", "")

    if action_type in ALWAYS_ASK_TYPES:
        return {"decision": "ask", "reason": f"action type '{action_type}' always needs confirmation"}

    if confidence < threshold:
        return {"decision": "ask", "reason": f"confidence {confidence} below threshold {threshold}"}

    if action_type in LOW_RISK_TYPES:
        return {"decision": "auto", "reason": f"low-risk action type '{action_type}'"}

    if action_type == "reply":
        if _has_commitment(action.get("text", "")):
            return {"decision": "ask", "reason": "reply contains a date/money commitment"}
        if policy == "conservative":
            return {"decision": "ask", "reason": "conservative policy always confirms replies"}
        if policy == "aggressive":
            return {"decision": "auto", "reason": "aggressive policy auto-sends replies"}
        if contact_whitelisted:
            return {"decision": "auto", "reason": "balanced policy auto-sends to whitelisted contacts"}
        return {"decision": "ask", "reason": "balanced policy confirms replies to non-whitelisted contacts"}

    return {"decision": "ask", "reason": f"unrecognized action type '{action_type}'"}

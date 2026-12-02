"""Normalizes agent-proposed option sets into the shape the TUI decision
panel (`dbox/tui/app.py`) and, later, Lark cards (`dbox/lark/cards.py`)
render: at most `prompts.MAX_OPTIONS` options, titles clipped to
`prompts.TITLE_DISPLAY_COLUMNS` display columns, the first option always
the one flagged recommended, and a safe fallback when the agent produced
nothing usable. `dbox/agents/prompts.py` asks the agent for this shape
already, but a prompt is a request, not a guarantee — this is what
actually enforces it.
"""
from __future__ import annotations

from typing import Any

from ..tui.layout import truncate
from .prompts import MAX_OPTIONS, TITLE_DISPLAY_COLUMNS

FALLBACK_TITLE = "自己输入决策"


def _title_of(raw: dict[str, Any]) -> str:
    return str(raw.get("label") or raw.get("title") or "").strip()


def _confidence_of(raw: dict[str, Any]) -> float:
    try:
        value = float(raw.get("confidence", 1.0))
    except (TypeError, ValueError):
        return 1.0
    return min(1.0, max(0.0, value))


def normalize(raw_options: list[dict[str, Any]] | None, *, width: int = TITLE_DISPLAY_COLUMNS) -> list[dict[str, Any]]:
    """Returns `[{"title", "detail", "why", "confidence", "recommended", "actions"}]`.

    At most `MAX_OPTIONS` entries; the first is always `recommended=True`
    and no other entry is. `title` is clipped to `width` display columns;
    when that actually truncates, the untruncated text is kept in `detail`
    so a caller with more room (e.g. a Lark card body) can still show it.
    """
    candidates = [o for o in (raw_options or []) if isinstance(o, dict) and _title_of(o)]
    if not candidates:
        return [{
            "title": FALLBACK_TITLE,
            "detail": "",
            "why": "",
            "confidence": 1.0,
            "recommended": True,
            "actions": [],
        }]

    out: list[dict[str, Any]] = []
    for i, raw in enumerate(candidates[:MAX_OPTIONS]):
        full_title = _title_of(raw)
        title = truncate(full_title, width)
        out.append({
            "title": title,
            "detail": full_title if title != full_title else "",
            "why": str(raw.get("why") or "").strip(),
            "confidence": _confidence_of(raw),
            "recommended": i == 0,
            "actions": raw.get("actions") or [],
        })
    return out


def describe_action(action: Any) -> str:
    """One short phrase for what an action *would* do, for the preview line
    the TUI decision panel shows under the selected option (design-v5.md:65
    「选中项下方预览将要执行的内容（例如将发出的回复稿）」).

    The past-tense half of this vocabulary lives in
    `dbox/agents/execute.py:_apply_store_action()`, which writes the same
    wording into the item's history after the action ran; the two are kept
    deliberately identical so「将执行：状态改为 done」and the「agent 已做」
    line afterwards read as the same sentence.
    """
    if not isinstance(action, dict):
        return ""
    atype = str(action.get("type") or "")
    text = str(action.get("text") or "").strip()
    to = str(action.get("to") or "").strip()
    if atype == "reply":
        return f"回复「{text}」" if text else "回复"
    if atype == "status":
        return f"状态改为 {to}"
    if atype == "next":
        return f"下一步改为 {text}"
    if atype == "snooze":
        return f"暂缓至 {text}"
    if atype == "priority":
        return f"优先级改为 {to}"
    if atype == "due":
        return f"截止日改为 {text}"
    if atype == "note":
        return f"记一笔「{text}」" if text else "记一笔"
    if atype == "run":
        return f"派 agent：{text}" if text else "派 agent"
    # An unknown type never reaches here from `dbox/agents/generate.py`
    # (its validator drops those), but a legacy generation row can carry one.
    return f"{atype}{f'：{text or to}' if (text or to) else ''}" if atype else ""


def describe_actions(actions: Any) -> str:
    """`describe_action()` over an option's whole action list; `""` when the
    option has no actions at all (the `normalize()` fallback option, and any
    option carried over from a legacy row that only had a label)."""
    parts = [p for p in (describe_action(a) for a in (actions or [])) if p]
    return " · ".join(parts)

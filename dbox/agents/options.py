"""Normalizes the option sets the engine stores (`label`/`why`/`actions`,
dbox/engine/agent.py) into the shape the TUI decision panel renders: at most
`MAX_OPTIONS` options, titles clipped to `TITLE_DISPLAY_COLUMNS` display
columns, the first option always the one flagged recommended, and a safe
fallback when nothing usable came back.
"""
from __future__ import annotations

from typing import Any

from ..tui.layout import truncate

# At most this many options per item, titles clipped to this many display columns.
MAX_OPTIONS = 3
TITLE_DISPLAY_COLUMNS = 24

FALLBACK_TITLE = "自己输入决策"


def _title_of(raw: dict[str, Any]) -> str:
    return str(raw.get("label") or raw.get("title") or "").strip()


def _confidence_of(raw: dict[str, Any]) -> float:
    try:
        value = float(raw.get("confidence", 1.0))
    except (TypeError, ValueError):
        return 1.0
    return min(1.0, max(0.0, value))


def _is_post(raw: dict[str, Any]) -> bool:
    return any(isinstance(a, dict) and a.get("type") in ("post", "post_drop") for a in raw.get("actions") or [])


def normalize(raw_options: list[dict[str, Any]] | None, *, width: int = TITLE_DISPLAY_COLUMNS) -> list[dict[str, Any]]:
    """Returns `[{"title", "detail", "why", "confidence", "recommended", "actions"}]`.

    At most `MAX_OPTIONS` entries besides held-post options (all kept); the first is always `recommended=True`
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

    # held posts awaiting review (and the "send none of them" option) are never cut by MAX_OPTIONS:
    # dropping them would hide a post that is waiting for a decision (12-11: 26 held on one item, 3 shown)
    posts = [o for o in candidates if _is_post(o)]
    rest = [o for o in candidates if not _is_post(o)]
    out: list[dict[str, Any]] = []
    for i, raw in enumerate(posts + rest[:MAX_OPTIONS]):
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

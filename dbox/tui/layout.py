"""Breakpoints, panel rectangles, and CJK-aware text measurement.

Terminal width is in display columns, not characters — a CJK wide character
costs 2. Every rect this module hands out is sized so writing exactly that many
display columns into it never overflows (see `tools/shot.py`'s overflow check).
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass

MIN_WIDTH = 70
MIN_HEIGHT = 14
SINGLE_COLUMN_MAX_WIDTH = 91
WIDE_BREAKPOINT = 130
SHORT_HEIGHT = 30
VERY_SHORT_HEIGHT = 20
LIST_SHARE = 0.42
LIST_CAP_WIDE = 96
LIST_SHARE_WIDE = 0.45


def display_width(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in s)


def truncate(s: str, width: int, ellipsis: str = "…") -> str:
    """Truncate `s` to at most `width` display columns, never splitting a wide
    character, appending `ellipsis` only when truncation actually happened."""
    if width <= 0:
        return ""
    if display_width(s) <= width:
        return s
    ell_w = display_width(ellipsis)
    budget = max(width - ell_w, 0)
    out: list[str] = []
    used = 0
    for ch in s:
        w = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if used + w > budget:
            break
        out.append(ch)
        used += w
    return "".join(out) + (ellipsis if width >= ell_w else "")


def slice_columns(s: str, start: int, width: int) -> str:
    """`width` display columns of `s` starting at column `start`, never
    splitting a wide character; pads with spaces if `s` runs out early.
    Used by the scrolling activity ticker."""
    out: list[str] = []
    col = 0
    for ch in s:
        w = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if col + w <= start:
            col += w
            continue
        if col < start:  # a wide char straddling the start boundary: pad instead of splitting it
            out.append(" " * (col + w - start))
            col += w
            continue
        if col + w > start + width:
            break
        out.append(ch)
        col += w
    result = "".join(out)
    return result + " " * max(width - display_width(result), 0)


def pad(s: str, width: int) -> str:
    """Pad/truncate `s` to exactly `width` display columns."""
    s = truncate(s, width)
    return s + " " * max(width - display_width(s), 0)


@dataclass(frozen=True)
class Rect:
    y: int
    x: int
    h: int
    w: int

    @property
    def empty(self) -> bool:
        return self.h <= 0 or self.w <= 0

    def overlaps(self, other: "Rect") -> bool:
        if self.empty or other.empty:
            return False
        return not (
            self.x + self.w <= other.x
            or other.x + other.w <= self.x
            or self.y + self.h <= other.y
            or other.y + other.h <= self.y
        )


EMPTY_RECT = Rect(0, 0, 0, 0)


@dataclass(frozen=True)
class Layout:
    width: int
    height: int
    too_small: bool
    dual_column: bool
    show_ticker: bool
    header: Rect
    tabs: Rect
    left: Rect
    right: Rect
    ticker: Rect
    keybar: Rect

    def panels(self) -> tuple[Rect, ...]:
        return (self.header, self.tabs, self.left, self.right, self.ticker, self.keybar)


def compute(width: int, height: int) -> Layout:
    """Lay out the main screen. Boundary is intentionally `<=` (not `<`) so the
    declared minimum size (70x14) itself is already "too small" — one cell of
    headroom is required to draw a usable panel inside it."""
    if width <= MIN_WIDTH or height <= MIN_HEIGHT:
        return Layout(width, height, True, False, False, *([EMPTY_RECT] * 6))

    # 页头：高度够时是 6 行（黑白 DBOX logo + 信息块），矮窗口收成 1 行状态栏
    header_h = 6 if height >= SHORT_HEIGHT else 1
    show_ticker = height >= VERY_SHORT_HEIGHT
    tabs_h = 1
    keybar_h = 1

    y = 0
    header = Rect(y, 0, header_h, width)
    y += header_h
    tabs = Rect(y, 0, tabs_h, width)
    y += tabs_h

    footer_h = keybar_h + (1 if show_ticker else 0)
    panel_top = y
    panel_h = max(height - panel_top - footer_h, 0)

    dual = width > SINGLE_COLUMN_MAX_WIDTH
    if dual:
        list_w = int(width * LIST_SHARE)
        if width > WIDE_BREAKPOINT:
            list_w = min(int(width * LIST_SHARE_WIDE), LIST_CAP_WIDE)
        left = Rect(panel_top, 0, panel_h, list_w)
        right = Rect(panel_top, list_w, panel_h, width - list_w)
    else:
        left = Rect(panel_top, 0, panel_h, width)
        right = EMPTY_RECT
    y = panel_top + panel_h

    ticker = Rect(y, 0, 1, width) if show_ticker else EMPTY_RECT
    if show_ticker:
        y += 1
    keybar = Rect(y, 0, keybar_h, width)

    return Layout(width, height, False, dual, show_ticker, header, tabs, left, right, ticker, keybar)

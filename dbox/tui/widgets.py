"""Generic rendering primitives shared by the main/decision/report/splash
screens in `dbox/tui/app.py`: rounded panels, justified text rows, progress
rows. Every helper writes at most the caller-given width in display columns,
so composing them correctly never overflows the enclosing window.
"""
from __future__ import annotations

import curses

from . import anim, layout, theme


def addstr(win, y: int, x: int, s: str, attr: int = 0) -> None:
    """`win.addstr` that tolerates the curses bottom-right-cell quirk; width
    correctness (never writing past the window) is the caller's job via
    `layout.truncate`/`layout.pad`, not something this swallows silently."""
    try:
        win.addstr(y, x, s, attr)
    except curses.error:
        pass


# Writable area of the last panel drawn into each window (keyed by id(win):
# curses windows don't take attributes). `inner_rect` reads it back.
_INNER: dict[int, tuple[int, int, int, int]] = {}


def draw_panel(win, title: str = "", title_right: str = "", attr: int = 0,
               title_attr: int | None = None, *, divider: bool = False) -> None:
    """A panel without a box (v6, after clig.dev「颜色/装饰有目的地用」and
    Lip Gloss/eza's open layouts): a bold title row, `title_right` right-aligned
    in grey, one blank row of air, then the body. `divider=True` draws a single
    vertical rule down the left edge — the only line between the two columns.

    `attr` is the rule's attribute; `title_attr` the title's (bold is added)."""
    h, w = win.getmaxyx()
    if h < 1 or w < 2:
        _INNER[id(win)] = (0, 0, 0, 0)
        return
    x0 = 0
    if divider:
        rule = theme.glyphs()["vert"]
        for y in range(h):
            addstr(win, y, 0, rule, attr)
        x0 = 2
    x0 = max(x0, 1)
    inner_w = max(w - x0 - 1, 0)
    title_w = 0
    if title and inner_w > 4:
        label = layout.truncate(title, inner_w)
        title_w = layout.display_width(label)
        addstr(win, 0, x0, label, (attr if title_attr is None else title_attr) | curses.A_BOLD)
    if title_right and inner_w > title_w + 4:
        label_r = layout.truncate(title_right, inner_w - title_w - 2)
        addstr(win, 0, x0 + inner_w - layout.display_width(label_r), label_r, theme.THEME.attr(dim=True))
    top = 2 if h > 4 else 1
    _INNER[id(win)] = (top, x0, max(h - top, 0), inner_w)


def inner_rect(win) -> tuple[int, int, int, int]:
    """(y, x, h, w) of the writable area of the panel last drawn into `win`."""
    if id(win) in _INNER:
        return _INNER[id(win)]
    h, w = win.getmaxyx()
    return 1, 1, max(h - 2, 0), max(w - 2, 0)


def text_row(win, y: int, x: int, width: int, left: str, right: str = "", attr: int = 0,
             right_attr: int | None = None) -> None:
    """One row with `left` grown to fill `width` and `right` right-aligned,
    e.g. a list row's title + relative time, or a detail field + its value.

    `right_attr` colors the right-aligned part independently (the header's
    status pills each carry their own semantic color while the stats text to
    their left does not); it never changes either part's width."""
    if width <= 0:
        return
    right = layout.truncate(right, width)
    right_w = layout.display_width(right)
    left_w = max(width - right_w - (1 if right else 0), 0)
    left = layout.pad(left, left_w)
    addstr(win, y, x, left, attr)
    if right:
        addstr(win, y, x + width - right_w, right, attr if right_attr is None else right_attr)


def list_row(win, y: int, x: int, width: int, left: str, tag: str = "", age: str = "",
             attr: int = 0, tag_attr: int | None = None, age_attr: int | None = None,
             tag_width: int = 12, age_width: int = 3) -> None:
    """A list row's first line: `left` grows, then a right-aligned tag column
    and a right-aligned relative-time column, each with its own attribute
    (design-v5.md 列表行: `[… 标题（grow）][最强标签 ≤12 列][相对时间 3 列]`).

    Keeping the tag in its own fixed column — rather than concatenating it into
    one right-aligned string with the age — is what lets the tag carry its
    semantic color while the age stays dim, and what keeps the ages of
    different rows aligned with each other."""
    if width <= 0:
        return
    age_w = min(age_width, width) if age else 0
    tag_w = min(tag_width, max(width - age_w, 0)) if tag else 0
    left_w = max(width - age_w - tag_w, 0)
    addstr(win, y, x, layout.pad(left, left_w), attr)
    for col_x, col_w, trail, text, text_attr in (
        # The tag column keeps one blank column on its right so the tag and the
        # relative time never run together ("新报告17h").
        (x + left_w, tag_w, 1 if age_w else 0, tag, tag_attr),
        (x + left_w + tag_w, age_w, 0, age, age_attr),
    ):
        if col_w <= 0:
            continue
        body = layout.truncate(text, max(col_w - trail, 0))
        gap = col_w - trail - layout.display_width(body)
        addstr(win, y, col_x, " " * gap, attr)
        addstr(win, y, col_x + gap, body, attr if text_attr is None else text_attr)
        if trail:
            addstr(win, y, col_x + col_w - trail, " " * trail, attr)


def sparkline(values: list[int], levels: str | None = None) -> str:
    """`[0, 2, 5, 9]` -> `▁▂▅▇`: one column per value, scaled against the
    series' own maximum. An all-zero series renders as the lowest level
    (a flat floor) rather than as blanks, so the bar keeps its width."""
    levels = levels or theme.spark_levels()
    if not values or not levels:
        return ""
    peak = max(values)
    if peak <= 0:
        return levels[0] * len(values)
    top = len(levels) - 1
    return "".join(levels[min(top, round(v * top / peak))] for v in values)


def dots(available: int, total: int, width: int | None = None) -> str:
    """`●●○` — `available` filled dots out of `total` (model-pool availability)."""
    total = max(total, 0)
    shown = total if width is None else min(total, width)
    on = max(0, min(available, shown))
    return theme.glyph("pool_on") * on + theme.glyph("pool_off") * (shown - on)


def progress_row(win, y: int, x: int, width: int, ratio: float, label: str = "", attr: int = 0) -> None:
    """`label` followed by a `▰▱` bar filling the remaining width."""
    if width <= 0:
        return
    label = layout.truncate(label, width)
    label_w = layout.display_width(label)
    bar_w = max(width - label_w - (1 if label else 0), 0)
    if label:
        addstr(win, y, x, label, attr)
    addstr(win, y, x + width - bar_w, anim.bar(ratio, bar_w), attr)


def breadcrumb(win, y: int, x: int, width: int, parts: list[str], right: str = "", attr: int = 0) -> None:
    """`轮到我 › D209 › 报告 run 449`-style path, `right` (e.g. `1/3 页`) right-aligned."""
    sep = " > " if theme.ascii_mode() else " › "
    text_row(win, y, x, width, sep.join(parts), right, attr)


def pulse_attr(base_attr: int, now: float | None = None) -> int:
    """`base_attr` on the bold phase of the 450ms pulse, dimmed on the off phase."""
    return base_attr | (curses.A_BOLD if anim.pulse(now) else curses.A_DIM)

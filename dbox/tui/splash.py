"""Startup splash: logo reveal -> 5-step loading checklist -> progress bar ->
blinking "press any key". `DBOX_NO_SPLASH=1` skips it entirely (checked by the
caller, not this module, so a skip doesn't even construct a window).

Below the full layout's minimum size it degrades to a one/two-line compact
form instead of clipping — there's no useful partial-logo rendering at 70x14.
"""
from __future__ import annotations

import os

from . import anim, layout, theme, widgets
from ..i18n import tr

STEPS = (tr("数据", "data"), tr("数据库", "database"), tr("模型池", "model pool"), tr("跟踪点", "watches"), tr("通知通道", "notify channel"))
STEP_DURATION = 0.35

LOGO = (
    "██████╗ ██████╗  ██████╗ ██╗  ██╗",
    "██╔══██╗██╔══██╗██╔═══██╗╚██╗██╔╝",
    "██║  ██║██████╔╝██║   ██║ ╚███╔╝ ",
    "██║  ██║██╔══██╗██║   ██║ ██╔██╗ ",
    "██████╔╝██████╔╝╚██████╔╝██╔╝ ██╗",
    "╚═════╝ ╚═════╝  ╚═════╝ ╚═╝  ╚═╝",
)

_FULL_MIN_H = len(LOGO) + 1 + len(STEPS) + 1 + 2
_FULL_MIN_W = 36

# design-v5.md 仪表头: 青→蓝→紫 down the six logo rows. The palette is the ANSI
# 16 slots, so the "gradient" is three bands rather than a continuous ramp.
_LOGO_TONES = ("logo1", "logo1", "logo2", "logo2", "logo3", "logo3")


def logo_tone(row: int) -> str:
    """Color name for logo row `row`, shared by the splash screen and the
    dashboard header so the two never drift apart."""
    if not _LOGO_TONES:
        return "accent"
    return _LOGO_TONES[min(row, len(_LOGO_TONES) - 1)]


def skip() -> bool:
    return bool(os.environ.get("DBOX_NO_SPLASH"))


def total_duration() -> float:
    return len(STEPS) * STEP_DURATION


def step_mark(index: int, elapsed: float, now: float | None = None) -> str:
    start = index * STEP_DURATION
    if elapsed < start:
        return " "
    if elapsed < start + STEP_DURATION:
        return anim.spinner(now)
    return theme.glyph("done")


def draw(win, elapsed: float, now: float | None = None) -> None:
    h, w = win.getmaxyx()
    if h < 1 or w < 1:
        return
    win.erase()
    if h >= _FULL_MIN_H and w >= _FULL_MIN_W:
        _draw_full(win, h, w, elapsed, now)
    else:
        _draw_compact(win, h, w, elapsed, now)


def _draw_full(win, h: int, w: int, elapsed: float, now: float | None) -> None:
    reveal = min(len(LOGO), int(elapsed / 0.12) + 1)
    logo_y = max((h - _FULL_MIN_H) // 2, 0)
    for i in range(reveal):
        text = layout.truncate(LOGO[i], w)
        x = max((w - layout.display_width(LOGO[i])) // 2, 0)
        widgets.addstr(win, logo_y + i, x, text, theme.THEME.attr(logo_tone(i), bold=True))

    steps_y = logo_y + len(LOGO) + 1
    label_w = min(24, w)
    done_mark = theme.glyph("done")
    for i, name in enumerate(STEPS):
        mark = step_mark(i, elapsed, now)
        if mark == done_mark:
            attr = theme.THEME.attr("success", bold=True)
        elif mark == " ":
            attr = theme.THEME.attr(dim=True)
        else:
            attr = theme.THEME.attr("accent", bold=True)
        line = layout.truncate(f"{mark} {name}{theme.glyph('ellipsis')}", label_w)
        x = max((w - layout.display_width(line)) // 2, 0)
        widgets.addstr(win, steps_y + i, x, line, attr)

    bar_y = steps_y + len(STEPS) + 1
    ratio = min(elapsed / total_duration(), 1.0) if total_duration() else 1.0
    bar_w = min(30, max(w - 10, 4))
    bar_x = max((w - bar_w) // 2, 0)
    widgets.addstr(win, bar_y, bar_x, anim.bar(ratio, bar_w), theme.THEME.attr("accent"))

    if elapsed >= total_duration() and h > bar_y + 2:
        caret = theme.glyph("caret") if anim.blink(now) else " "
        prompt = layout.truncate(tr(f"按任意键进入 {caret}", f"press any key {caret}"), w)
        px = max((w - layout.display_width(prompt)) // 2, 0)
        widgets.addstr(win, bar_y + 2, px, prompt)


def _draw_compact(win, h: int, w: int, elapsed: float, now: float | None) -> None:
    done = int(min(elapsed, total_duration()) / STEP_DURATION)
    done = min(done, len(STEPS))
    label = layout.truncate(tr(f"{anim.spinner(now)} dbox 启动中 {done}/{len(STEPS)}", f"{anim.spinner(now)} dbox starting {done}/{len(STEPS)}"), w)
    widgets.addstr(win, max(h // 2 - 1, 0), max((w - layout.display_width(label)) // 2, 0), label)
    if h >= 2:
        ratio = min(elapsed / total_duration(), 1.0) if total_duration() else 1.0
        bar_w = max(min(w - 4, 20), 1)
        widgets.addstr(win, min(h // 2 + 1, h - 1), max((w - bar_w) // 2, 0), anim.bar(ratio, bar_w))

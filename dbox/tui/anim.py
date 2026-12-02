"""Animation clock: spinner/progress-bar/pulse/ticker frame selection.

A single 150ms-resolution frame counter drives everything so callers stay
deterministic under test (pass `now=`) and so the whole animation system can be
turned off at once with `DBOX_NO_ANIM=1` (the idle main loop then skips redraws —
see `anim.active()`).
"""
from __future__ import annotations

import os
import time

from . import theme

NO_ANIM_SPINNER = "▶"
NO_ANIM_SPINNER_ASCII = ">"

PERIOD_MS = 150  # the one animation tick; also the main-loop getch timeout


def no_anim() -> bool:
    return bool(os.environ.get("DBOX_NO_ANIM"))


def active() -> bool:
    """Whether the main loop should schedule periodic redraws for animated frames."""
    return not no_anim()


def _now_ms(now: float | None) -> float:
    return (time.monotonic() if now is None else now) * 1000.0


def frame(period_ms: int = PERIOD_MS, now: float | None = None) -> int:
    """Monotonic frame index for a given period; always 0 when DBOX_NO_ANIM is set."""
    if no_anim():
        return 0
    return int(_now_ms(now) // period_ms)


#: Claude Code's own "thinking" glyph, played forward then back (12-02: when
#: the agent is Claude, use Claude's waiting animation).
CLAUDE_FRAMES = "·✢✳✶✻✽✻✶✳✢"


def spinner(now: float | None = None, model: str | None = None) -> str:
    """One spinner frame. `model` picks the glyph set: a Claude model gets
    Claude's star animation, anything else the braille dots."""
    if no_anim():
        return NO_ANIM_SPINNER_ASCII if theme.ascii_mode() else NO_ANIM_SPINNER
    if model and "claude" in model.lower() and not theme.ascii_mode():
        return CLAUDE_FRAMES[frame(PERIOD_MS, now) % len(CLAUDE_FRAMES)]
    frames = theme.spinner_frames()
    return frames[frame(PERIOD_MS, now) % len(frames)]


def pulse(now: float | None = None) -> bool:
    """450ms bold<->dim pulse used by the new-report pill and row tags. True = bold phase."""
    if no_anim():
        return True
    return frame(450, now) % 2 == 0


def blink(now: float | None = None) -> bool:
    """450ms cursor blink for the splash screen and text input."""
    return pulse(now)


def bar(ratio: float, width: int) -> str:
    if width <= 0:
        return ""
    ratio = max(0.0, min(1.0, ratio))
    filled = round(width * ratio)
    full, empty = theme.glyph("bar_full"), theme.glyph("bar_empty")
    return full * filled + empty * (width - filled)


def ticker_offset(text_width: int, window: int, now: float | None = None) -> int:
    """Scroll position (in display columns) for the bottom activity ticker.
    Static (0) under DBOX_NO_ANIM or when the text already fits the window."""
    span = max(text_width - window, 0)
    if span == 0 or no_anim():
        return 0
    period = 300
    cycle = span * 2
    pos = frame(period, now) % cycle
    return pos if pos <= span else cycle - pos

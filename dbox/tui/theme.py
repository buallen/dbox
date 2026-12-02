"""Semantic colors and glyphs for the TUI.

Pure functions here don't need a live curses screen, so they're testable headless;
only `Theme.setup()` touches `curses.start_color()`/`init_pair()` and is only called
once a real screen exists (see `dbox/tui/app.py`).
"""
from __future__ import annotations

import os

import curses

GLYPHS: dict[str, str] = {
    "unread": "●",
    "running": "⠹",
    "pending": "★",
    "failed": "✗",
    "new_report": "●",
    "reply": "↩",
    "cursor": "❯",
    "bar_full": "▰",
    "bar_empty": "▱",
    "corner_tl": "╭",
    "corner_tr": "╮",
    "corner_bl": "╰",
    "corner_br": "╯",
    "horiz": "─",
    "vert": "│",
    "ellipsis": "…",
    "caret": "▌",
    "done": "✓",
    # Dashboard/detail extras (design-v5.md 仪表头 / 详情面板)
    "play": "▶",
    "pool_on": "●",
    "pool_off": "○",
    "step_todo": "○",
    "refresh": "↻",
    "section": "▍",
}

GLYPHS_ASCII: dict[str, str] = {
    "unread": "*",
    "running": ">",
    "pending": "!",
    "failed": "x",
    "new_report": "*",
    "reply": "<",
    "cursor": ">",
    "bar_full": "#",
    "bar_empty": "-",
    "corner_tl": "+",
    "corner_tr": "+",
    "corner_bl": "+",
    "corner_br": "+",
    "horiz": "-",
    "vert": "|",
    "ellipsis": "...",
    "caret": "|",
    "done": "v",
    "play": ">",
    "pool_on": "*",
    "pool_off": "o",
    "step_todo": "o",
    "refresh": "~",
    "section": "|",
}

SPINNER_FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
SPINNER_FRAMES_ASCII = "|/-\\"

# Ramp for the header's 今日活动柱 (design-v5.md 仪表头). Low to high; all five
# are East Asian "Ambiguous" and therefore one display column wide.
SPARK_LEVELS = "▁▂▃▅▇"
SPARK_LEVELS_ASCII = ".:-=#"

_PAIR_COLOR = {
    "accent": "COLOR_CYAN",
    "success": "COLOR_GREEN",
    "warning": "COLOR_YELLOW",
    "error": "COLOR_RED",
    "info": "COLOR_BLUE",
    # The logo gradient's bottom rows and the sender name in 最新消息
    # (design-v5.md: 时间 + 人名品红 + 正文 dim).
    "magenta": "COLOR_MAGENTA",
    # Logo rows, top to bottom (splash.logo_tone). Separate names so the
    # mono scheme can print the logo in plain text color without touching accents.
    "logo1": "COLOR_CYAN",
    "logo2": "COLOR_BLUE",
    "logo3": "COLOR_MAGENTA",
}

#: `ui.theme`. "mono" = black / white / grey only: the terminal's own
#: background and text color, grey for secondary text, bold for emphasis,
#: reverse video for the selection (12-02: 「颜色保守一点」→「还是黑白灰吧」).
#: Works the same on light and dark terminals. "color" = bright ANSI accents.
SCHEMES = ("mono", "color")
DEFAULT_SCHEME = "mono"
_MONO_GREY = 244        # xterm-256 mid grey: readable on both white and black backgrounds


def ascii_mode() -> bool:
    return bool(os.environ.get("DBOX_ASCII")) or os.environ.get("TERM") == "dumb"


def no_color() -> bool:
    return bool(os.environ.get("NO_COLOR"))


def glyphs() -> dict[str, str]:
    return dict(GLYPHS_ASCII) if ascii_mode() else dict(GLYPHS)


def glyph(name: str) -> str:
    return glyphs()[name]


def spinner_frames() -> str:
    return SPINNER_FRAMES_ASCII if ascii_mode() else SPINNER_FRAMES


def spark_levels() -> str:
    return SPARK_LEVELS_ASCII if ascii_mode() else SPARK_LEVELS


class Theme:
    """Registers color pairs against a live curses screen. Falls back to
    bold/dim/reverse only (no color pairs) when `NO_COLOR` is set or the
    terminal doesn't support color."""

    def __init__(self) -> None:
        self._pairs: dict[str, int] = {}
        self._ready = False
        self.scheme = "color"

    def reset(self) -> None:
        """Forget the registered pairs so the next `setup()` re-registers them.

        The module-level `THEME` is a singleton, so a process that renders more
        than one screen against more than one curses state — `tools/shot.py`
        rendering several frames, or a test rendering several screenshots —
        would otherwise keep pair numbers from the first screen while the new
        screen's pair table is empty, and every `attr()` would silently lose
        its color."""
        self._pairs.clear()
        self._ready = False
        self.scheme = "color"

    def setup(self, scheme: str | None = None) -> None:
        if self._ready:
            return
        self._ready = True
        if no_color() or not curses.has_colors():
            return
        curses.use_default_colors()
        wanted = os.environ.get("DBOX_THEME") or scheme or DEFAULT_SCHEME
        if wanted != "color":
            # mono: no color pairs at all except one grey for secondary text
            self.scheme = "mono"
            if getattr(curses, "COLORS", 8) >= 256:
                curses.init_pair(1, _MONO_GREY, -1)
                self._pairs["muted"] = 1
            return
        self.scheme = "color"
        for n, name in enumerate(_PAIR_COLOR, start=1):
            curses.init_pair(n, getattr(curses, _PAIR_COLOR[name]), -1)
            self._pairs[name] = n

    @property
    def mono(self) -> bool:
        return self.scheme == "mono"

    def base(self) -> int:
        """Window background attribute (`win.bkgd`): always the terminal's own."""
        return 0

    def attr(self, name: str = "", *, bold: bool = False, dim: bool = False, reverse: bool = False) -> int:
        a = 0
        if self.mono and (dim or name == "muted") and "muted" in self._pairs:
            # A_DIM looks different on every terminal; mono draws it as one grey
            name, dim = "muted", False
        if name in self._pairs:
            a |= curses.color_pair(self._pairs[name])
        elif name == "muted":
            dim = True
        if bold:
            a |= curses.A_BOLD
        if dim:
            a |= curses.A_DIM
        if reverse:
            a |= curses.A_REVERSE
        return a


THEME = Theme()

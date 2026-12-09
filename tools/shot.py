#!/usr/bin/env python3
"""Render one static frame of the dbox TUI to a PNG by driving the real
`dbox.tui.app` draw functions through a fake curses `Win` — same technique the
legacy screenshot tool used to drive `dbox_tui.py` directly, without an
`initscr()`/real terminal. Doubles as the layout regression check: every
`Win.addstr` that would write past its window's declared width records an
overflow instead of silently clipping, and this script's last stdout line
reports how many happened.

Usage: shot.py WIDTH HEIGHT OUT.png [main|decision|report|splash] [--data DIR]
       shot.py --demo [DIR]   # anonymized demo data -> the README asset set
                              # (default docs/assets: main.gif, decision.png,
                              #  splash.png, lark-card.png)

`--demo` never touches `--data`: it builds its own throwaway items.json + agent.db
with made-up items (no real names/ids) in a temp dir, and renders under a config
built from `DEFAULTS` rather than the renderer's own `~/.config/dbox/config.toml`,
so a committed README asset can't carry a real app id, Jira host or `user · host`.
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
import tempfile
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import curses

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dbox import config as config_mod
from dbox.i18n import tr
from dbox import db as db_mod
from dbox import fontset as fontset_mod
from dbox import paths as paths_mod
from dbox.lark import cardshot as cardshot_mod
from dbox.store import Store
from dbox.tui import app as app_mod
from dbox.tui import splash as splash_mod
from dbox.tui import theme as theme_mod

# Every cell is painted as "fill the cell's background rect, then draw the
# character at the cell origin", so a face whose advance for a character is
# wider than the column width `_char_width` gives it gets its right-hand side
# painted over by the next cell — which is what turned D into C and M into N
# when this rendered with the (proportional) Arial Unicode fallback. A usable
# face therefore has to keep *every* glyph the TUI draws inside its column.
_PROBE_GLYPHS = "".join(sorted(set(
    "".join(theme_mod.GLYPHS.values()) + theme_mod.SPINNER_FRAMES + theme_mod.SPARK_LEVELS
    # The ANSI Shadow logo's own characters (full block + double box drawing).
    # They were missing from this probe while the header still drew them, so a
    # face that rendered them wider than one column would have silently
    # produced the overlapping, misaligned logo instead of being rejected here.
    # The logo rows are padded with spaces, which no face "draws" — they have
    # to come out or every candidate fails the probe on the blank glyph.
    + "".join(splash_mod.LOGO).replace(" ", "") + "›»▶"
)))
_PROBE_CJK = "决策箱轮到我执行中等对方"
_PROBE_ASCII = "DBOXMNiW0189/\\|_"
# Unassigned plane-15 code point: whatever a face draws for it is its .notdef,
# so an identical bitmap for a real character means that character is missing.
_NOTDEF = "\U000ffffd"

# The candidate font files and spec parsing live in `dbox/fontset.py`: the
# card renderer (`dbox/lark/cardshot.py`) resolves its face from the same
# `DBOX_SHOT_FONT` / `shot.font` setting and the same lists, so a README's
# screenshots and card illustrations come out in one typeface.
_MONO_CJK_CANDIDATES = fontset_mod.MONO_CJK_CANDIDATES
_COMBO_LATIN = fontset_mod.COMBO_LATIN
_COMBO_CJK = fontset_mod.COMBO_CJK

_ANSI_16 = (
    (0, 0, 0), (205, 49, 49), (13, 188, 121), (229, 229, 16), (36, 114, 200), (188, 63, 188),
    (17, 168, 205), (229, 229, 229), (102, 102, 102), (241, 76, 76), (35, 209, 139), (245, 245, 67),
    (59, 142, 234), (214, 112, 214), (41, 184, 219), (255, 255, 255),
)


def _char_width(ch: str) -> int:
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("width", type=int, nargs="?")
    parser.add_argument("height", type=int, nargs="?")
    parser.add_argument("out", nargs="?")
    parser.add_argument("mode", nargs="?", default="main", choices=("main", "decision", "report", "splash"))
    parser.add_argument("--data", default=None, help="dbox data dir (defaults to the XDG data dir)")
    parser.add_argument("--demo", nargs="?", const="docs/assets", default=None, metavar="DIR",
                         help="render the README asset set from built-in anonymized demo data into "
                              "DIR (default docs/assets) instead of a single-mode PNG")
    args = parser.parse_args(argv)
    if args.demo is None and (args.width is None or args.height is None or args.out is None):
        parser.error("width, height and out are required unless --demo is given")
    return args


class _FakeWin:
    """Stand-in for a curses window: records text into a shared grid and
    reports (rather than crashes on) writes past its declared width/height,
    via the `overflow` list captured by the closure in `main()`."""

    def __init__(self, grid, overflow, total_w, total_h, h, w, y0, x0):
        self._grid, self._overflow = grid, overflow
        self._total_w, self._total_h = total_w, total_h
        self.h, self.w, self.y0, self.x0 = h, w, y0, x0
        self.bg = 0

    def getmaxyx(self):
        return (self.h, self.w)

    def _put(self, y, x, s, a=0, insert=False):
        if y < 0 or y >= self.h:
            raise curses.error("y")
        for ch in s:
            k = _char_width(ch)
            if x + k > self.w:
                if insert:
                    break
                self._overflow.append((self.y0 + y, s[:20]))
                raise curses.error("x")
            gy, gx = self.y0 + y, self.x0 + x
            if 0 <= gy < self._total_h and 0 <= gx < self._total_w:
                self._grid[gy][gx] = (ch, a | self.bg)
                if k == 2 and gx + 1 < self._total_w:
                    self._grid[gy][gx + 1] = ("", a | self.bg)
            x += k

    def addstr(self, y, x, s, a=0):
        self._put(y, x, s, a)

    def insstr(self, y, x, s, a=0):
        self._put(y, x, s, a, insert=True)

    def addch(self, y, x, ch, a=0):
        self._put(y, x, ch if isinstance(ch, str) else chr(ch), a)

    def bkgd(self, ch, a=0):
        self.bg = a
        self._fill(" ", a)

    def erase(self):
        self._fill(" ", self.bg)

    clear = erase

    def _fill(self, ch, a):
        for y in range(self.h):
            for x in range(self.w):
                gy, gx = self.y0 + y, self.x0 + x
                if 0 <= gy < self._total_h and 0 <= gx < self._total_w:
                    self._grid[gy][gx] = (ch, a)

    def __getattr__(self, _name):  # refresh/keypad/timeout/nodelay/... are no-ops here
        return lambda *a, **k: None


def _patch_curses_static(w, h) -> tuple[dict, dict]:
    """Patch the parts of curses that don't depend on a particular grid (color
    pairs, capability flags). Called once per render so color-pair numbers
    registered by the first frame still resolve to the same RGB in later
    frames of a multi-frame (`--demo`) render."""
    pairs: dict[int, tuple[int, int]] = {0: (-1, -1)}
    custom: dict[int, tuple[int, int, int]] = {}
    curses.color_pair = lambda n: n << 8
    curses.pair_number = lambda a: (a >> 8) & 0xFF
    curses.init_pair = lambda n, f, b: pairs.__setitem__(n, (f, b))
    curses.init_color = lambda n, r, g, b: custom.__setitem__(n, (r * 255 // 1000, g * 255 // 1000, b * 255 // 1000))
    curses.use_default_colors = lambda: None
    curses.curs_set = lambda n: None
    curses.has_colors = lambda: True
    curses.can_change_color = lambda: False
    curses.update_lines_cols = lambda: None
    curses.def_prog_mode = curses.reset_prog_mode = curses.endwin = lambda: None
    curses.COLORS = 256
    curses.COLOR_PAIRS = 256
    return pairs, custom


def _bind_grid(grid, overflow, w, h) -> None:
    """Point `curses.newwin` at a (fresh) grid/overflow pair for one frame."""
    curses.newwin = lambda nh, nw, ny, nx: _FakeWin(grid, overflow, w, h, nh, nw, ny, nx)


def _new_grid(w, h):
    return [[(" ", 0) for _ in range(w)] for _ in range(h)]


def _patch_curses(grid, overflow, w, h) -> tuple[dict, dict]:
    pairs, custom = _patch_curses_static(w, h)
    _bind_grid(grid, overflow, w, h)
    return pairs, custom


def _xterm_rgb(n: int, custom: dict, bg: bool = False) -> tuple[int, int, int]:
    if n in custom:
        return custom[n]
    if n == -1:
        return (24, 24, 28) if bg else (204, 208, 214)
    if n < 16:
        return _ANSI_16[n]
    if n < 232:
        n -= 16
        lv = (0, 95, 135, 175, 215, 255)
        return (lv[n // 36], lv[n // 6 % 6], lv[n % 6])
    g = 8 + (n - 232) * 10
    return (g, g, g)


_expand = fontset_mod.expand
_parse_spec = fontset_mod.parse_spec
_load_face = fontset_mod.load_face


def _bitmap(face, ch: str) -> bytes:
    from PIL import Image, ImageDraw

    img = Image.new("L", (48, 48), 0)
    ImageDraw.Draw(img).text((6, 6), ch, font=face, fill=255)
    return img.tobytes()


def _blank_bitmaps(face) -> tuple[bytes, bytes]:
    """`face`'s own blank and .notdef bitmaps, memoized *on the face object*.

    A module-level dict keyed on `id(face)` is wrong here: `_best_size` builds
    and drops one face per candidate size, and CPython hands the freed address
    to the next face, so a recycled key made a *missing* glyph get compared
    against some earlier face's blank/.notdef bitmaps — it differed from them,
    and the glyph read as present. Hanging the memo off the face ties it to the
    object's own lifetime, so a reused address can never carry stale bitmaps."""
    cached = getattr(face, "_dbox_blank", None)
    if cached is None:
        cached = (_bitmap(face, " "), _bitmap(face, _NOTDEF))
        try:
            face._dbox_blank = cached
        except (AttributeError, TypeError):
            pass  # a face that refuses attributes just gets re-probed
    return cached


def _draws(face, ch: str) -> bool:
    """True when `face` has a real glyph for `ch` (not blank, not .notdef)."""
    blank, notdef = _blank_bitmaps(face)
    bm = _bitmap(face, ch)
    return bm != blank and bm != notdef


def _fits(face, ch: str, cell_w: int) -> bool:
    return face.getlength(ch) <= _char_width(ch) * cell_w + 0.5


def _cell_sized(face, ch: str, cell_w: int) -> bool:
    """The glyph's advance *is* its column, not merely no wider than it. This
    is what separates a terminal font from a proportional one shrunk until it
    happens to fit: a proportional face can never give every character the
    same advance."""
    return abs(face.getlength(ch) - _char_width(ch) * cell_w) <= 0.5


def _covers(face, chars: str, cell_w: int, strict: bool = False) -> bool:
    check = _cell_sized if strict else _fits
    return all(_draws(face, c) and check(face, c, cell_w) for c in chars)


def _best_size(path: Path, index: int, cell_w: int, probe: str, strict: bool = False) -> int | None:
    """Largest size (down to 9px) at which every character of `probe` sits
    correctly in its column. `None` when no size works — for `strict=True` that
    means the face is not a terminal font and must not be used on its own."""
    for size in range(cell_w * 2, 8, -1):
        face = _load_face(path, index, size)
        if face is not None and _covers(face, probe, cell_w, strict):
            return size
    return None


# Which face inside a TTC a family name refers to: shared with
# `dbox/lark/cardshot.py` so a card illustration and these screenshots come out
# of the same face of the same file, not just the same file.
_scan_faces = fontset_mod.scan_faces


class FontSet:
    """The faces a screenshot is rasterized with, resolved per character.

    A single terminal font covering CJK + box drawing is the happy path and
    makes `for_char` return the same face every time; the combo fallback keeps
    a latin monospace first and a CJK face behind it, so each character is
    drawn by the first face that both has the glyph and keeps it inside its
    column."""

    def __init__(self, faces: list, cell_w: int, size: int, label: str, bold: list | None = None,
                 spec: str | None = None) -> None:
        self.faces = faces
        self.bold = bold or [None] * len(faces)
        self.cell_w = cell_w
        self.size = size
        self.label = label
        # The `DBOX_SHOT_FONT` / `shot.font` value that reproduces this set, or
        # None when it came from the multi-face combo fallback or Pillow's
        # built-in default — neither of which a single spec string can pin.
        self.spec = spec
        self._cache: dict[str, int] = {}

    def for_char(self, ch: str, bold: bool = False):
        index = self._cache.get(ch)
        if index is None:
            index = self._cache[ch] = self._resolve(ch)
        if bold and self.bold[index] is not None:
            return self.bold[index]
        return self.faces[index]

    def _resolve(self, ch: str) -> int:
        for i, face in enumerate(self.faces):
            if _draws(face, ch) and _fits(face, ch, self.cell_w):
                return i
        for i, face in enumerate(self.faces):
            if _draws(face, ch):
                return i
        return len(self.faces) - 1


def _spec_fontset(spec: str, cell_w: int) -> FontSet | None:
    path, index = _parse_spec(spec)
    if not path.exists():
        print(f"shot: font {path} not found, falling back to probing", file=sys.stderr)
        return None
    size = _best_size(path, index, cell_w, _PROBE_ASCII) or cell_w * 2
    face = _load_face(path, index, size)
    if face is None:
        print(f"shot: font {path} could not be loaded, falling back to probing", file=sys.stderr)
        return None
    return FontSet([face], cell_w, size, f"{path.name}#{index}", spec=f"{path}#{index}")


def _probe_fontset(cell_w: int) -> FontSet | None:
    probe = _PROBE_ASCII + _PROBE_GLYPHS + _PROBE_CJK
    for raw, families in _MONO_CJK_CANDIDATES:
        path = _expand(raw)
        if not path.exists():
            continue
        for index, bold_index in _scan_faces(path, families):
            size = _best_size(path, index, cell_w, probe, strict=True)
            if size is None:
                continue
            face = _load_face(path, index, size)
            if face is None:
                continue
            bold = _load_face(path, bold_index, size) if bold_index is not None else None
            if bold is not None and not _covers(bold, probe, cell_w):
                bold = None  # a bold cut that outgrows the cell would clip
            return FontSet([face], cell_w, size, f"{path.name}#{index}", [bold], spec=f"{path}#{index}")
    return None


def _combo_fontset(cell_w: int) -> FontSet | None:
    faces, names, size = [], [], 0
    for raw in _COMBO_LATIN:
        path = _expand(raw)
        if not path.exists():
            continue
        best = _best_size(path, 0, cell_w, _PROBE_ASCII)
        if best is not None:
            faces.append(_load_face(path, 0, best))
            names.append(path.name)
            size = best
            break
    for raw in _COMBO_CJK:
        path = _expand(raw)
        if not path.exists():
            continue
        face = _load_face(path, 0, size or cell_w * 2)
        if face is not None and _draws(face, "决"):
            faces.append(face)
            names.append(path.name)
            break
    faces = [f for f in faces if f is not None]
    if not faces:
        return None
    return FontSet(faces, cell_w, size or cell_w * 2, " + ".join(names))


def build_fontset(cell_w: int = 8, cfg: dict | None = None) -> FontSet:
    """`DBOX_SHOT_FONT` / config `shot.font` first, then the candidate probe,
    then the latin+CJK combo, then whatever Pillow ships."""
    from PIL import ImageFont

    spec = fontset_mod.configured_spec(cfg)
    for build in (lambda: _spec_fontset(spec, cell_w) if spec else None, lambda: _probe_fontset(cell_w),
                  lambda: _combo_fontset(cell_w)):
        fontset = build()
        if fontset is not None:
            return fontset
    size = cell_w * 2
    return FontSet([ImageFont.load_default(size=size)], cell_w, size, "pillow-default")


def _grid_to_image(grid, w: int, h: int, pairs: dict, custom: dict, fontset: "FontSet | None" = None):
    """Render the character grid to a Pillow `Image`, or `None` if Pillow isn't
    installed. Shared by single-frame PNG shots and multi-frame `--demo` GIFs."""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None

    cw, ch = 8, 19
    fontset = fontset or build_fontset(cw)

    img = Image.new("RGB", (w * cw + 16, h * ch + 16), _xterm_rgb(-1, custom, bg=True))
    draw = ImageDraw.Draw(img)
    for y in range(h):
        for x in range(w):
            ch_, a = grid[y][x]
            if ch_ == "":
                continue
            fg_n, bg_n = pairs.get((a >> 8) & 0xFF, (-1, -1))
            # Terminals render A_BOLD on one of the low 8 ANSI slots as that
            # slot's bright twin; mirroring that here is what keeps the bold
            # pills and titles legible as *color*, not just as a heavier face.
            if a & curses.A_BOLD and 0 <= fg_n < 8:
                fg_n += 8
            fg, bg = _xterm_rgb(fg_n, custom), _xterm_rgb(bg_n, custom, bg=True)
            if a & curses.A_REVERSE:
                fg, bg = (bg if bg_n != -1 else _xterm_rgb(-1, custom, bg=True)), (fg if fg_n != -1 else _xterm_rgb(-1, custom))
            if a & curses.A_DIM:
                fg = tuple(int(p * 0.55 + q * 0.45) for p, q in zip(fg, bg))
            k = _char_width(ch_)
            px, py = 8 + x * cw, 8 + y * ch
            draw.rectangle([px, py, px + cw * k - 1, py + ch - 1], fill=bg)
            if ch_ != " ":
                draw.text((px, py + 1), ch_, font=fontset.for_char(ch_, bold=bool(a & curses.A_BOLD)), fill=fg)
            if a & curses.A_UNDERLINE:
                draw.line([px, py + ch - 2, px + cw * k - 1, py + ch - 2], fill=fg)
    return img


# ---- demo data for the README asset set -------------------------------------
#
# Made-up items only: the names are Alice/Bob/王五-style placeholders and the
# scenarios are generic ("确认发布时间窗口"), so nothing here can collide with
# tools/scan_private.py's deny list, which reads real colleague names live.
# Timestamps are built relative to "now" at render time, so a regenerated asset
# always shows fresh ages (7m / 2h) instead of drifting into "几天前".

_TZ8 = timezone(timedelta(hours=8))
# 120x42 is the size design-v5.md's reference frames were drawn at.
DEMO_SIZE = (120, 42)
# 30 frames x 150ms = one 4.5s loop, which is both > the task's 24-frame floor
# and a whole number of spinner cycles (10 frames) and pulses (3 frames).
DEMO_GIF_FRAMES = 30
DEMO_FRAME_MS = 150
#: Files `--demo` writes into its output directory.
DEMO_ASSETS = ("main.gif", "decision.png", "splash.png", "lark-card.png")


def demo_cfg() -> dict[str, Any]:
    """The config the demo assets render under.

    Deliberately built from `config.DEFAULTS` instead of `config.load()`: the
    header prints `user · host`, Lark/模型池 state and Jira links straight out
    of config, and these images get committed, so they must not be able to
    pick up whatever the person rendering them has in their own config file.
    """
    cfg = copy.deepcopy(config_mod.DEFAULTS)
    cfg["jira"]["base_url"] = "https://example.atlassian.net"
    cfg["github"]["user"] = "example-user"
    cfg["lark"]["app_id"] = "demo-app"                              # header: Lark ● 已配置
    cfg["models"]["claude"]["order"] = ["model-a", "model-b", "model-c"]
    cfg["models"]["gpt"]["order"] = ["model-x", "model-y", "model-z"]
    cfg["ui"]["identity"] = "demo · dbox"
    return cfg


def _stamp(now: datetime, **delta: float) -> str:
    return (now - timedelta(**delta)).strftime("%Y-%m-%d %H:%M:%S")


def _demo_item(
    item_id: str, title: str, kind: str, priority: str, status: str, *, minutes: float,
    who: str = "", next_step: str = "", context: str = "", watch: list[dict] | None = None,
    links: list[str] | None = None, unread: bool = False, due: str | None = None,
    recent: list[tuple[str, str, float]] | None = None, pending_confirm: bool = False,
    now: datetime,
) -> dict[str, Any]:
    """One demo item. `minutes` is how long ago it last changed (what the list's
    relative-time column shows); `recent` is `[(who, text, minutes_ago)]` for the
    详情面板's 最新消息 section, stored in the same `watch_state` shape a real
    watcher writes."""
    changed = _stamp(now, minutes=minutes)
    item: dict[str, Any] = {
        "id": item_id, "title": title, "kind": kind, "priority": priority, "status": status,
        "who": who, "due": due, "next": next_step, "context": context,
        "links": links or [], "watch": watch or [],
        "created": _stamp(now, minutes=minutes + 2880), "changed_at": changed,
        "history": [{"at": _stamp(now, minutes=minutes + 2880), "by": "cli", "note": tr("新建", "created")}],
        "unread": unread,
    }
    if recent:
        item["watch_state"] = {"demo": {
            "summary": "", "ball_in_my_court": status == "todo",
            "recent": [{"time": _stamp(now, minutes=mins), "who": sender, "text": text}
                       for sender, text, mins in recent],
        }}
    if pending_confirm:
        item["pending_confirm"] = True
    return item


def _demo_items(now: datetime) -> list[dict[str, Any]]:
    mk = lambda *a, **kw: _demo_item(*a, now=now, **kw)  # noqa: E731 - keeps the table below readable
    return [
        mk("D01", tr("核对预发布环境与生产的数据是否一致", "Check staging and production data match"), "执行", "P0", "todo", minutes=7,
           who="Alice", next_step=tr("跑一次校验脚本，确认两边数字对齐", "run the check script once and confirm the numbers match"), unread=True,
           context=tr("上线前的最后一项检查", "the last check before release"), links=["https://github.com/example/app/pull/128"],
           watch=[{"type": "gh_pr", "repo": "example/app", "number": 128}],
           recent=[("Alice", tr("校验脚本我放在 scripts/ 下了，你跑一下就行", "the check script is under scripts/, just run it"), 41)]),
        mk("D06", tr("回复客户关于数据导出格式的询问", "Reply to the customer about the export format"), "回复", "P0", "todo", minutes=22,
           who="Carol", unread=True, pending_confirm=True,
           next_step=tr("确认能不能按客户要的 CSV 字段顺序导出", "confirm we can export in the CSV column order the customer wants"),
           watch=[{"type": "mail_thread", "subject": tr("数据导出格式", "data export format"), "label": tr("客户邮件", "customer email")}],
           recent=[("Carol", tr("客户想确认导出的字段顺序能不能固定下来", "the customer wants to know whether the export column order can be fixed"), 55)]),
        mk("D03", tr("新服务默认日志等级定 info 还是 debug", "Default log level for the new service: info or debug"), "决定", "P1", "todo", minutes=48,
           next_step=tr("选一个写进配置模板", "pick one for the config template"), context=tr("两种都能工作，差别在线上噪音和排查成本", "both work; the difference is log noise vs. debugging cost")),
        mk("D07", tr("定时任务偶发超时", "Nightly job times out now and then"), "执行", "P1", "todo", minutes=95,
           next_step=tr("确认是任务本身慢还是依赖的接口慢", "is the job slow, or the API it calls?"),
           watch=[{"type": "jira", "key": "OPS-312"}]),
        mk("D05", tr("旧版本下线后的 24 小时监控", "Watch the 24h after the old version goes away"), "跟进", "P1", "todo", minutes=43, unread=True,
           next_step=tr("看一眼错误率和调用量，没问题就关掉", "glance at error rate and call volume, then close"),
           context=tr("下线时间已在发布群同步过", "the shutdown time was posted in the release chat")),
        mk("D10", tr("整理周会纪要并分发", "Write up and share the weekly meeting notes"), "执行", "P2", "todo", minutes=12,
           next_step=tr("把纪要整理成 5 条结论发到群里", "turn the notes into 5 conclusions and post them"),
           watch=[{"type": "claude_session", "session": "demo-session", "label": tr("Claude 会话", "Claude session")}]),
        mk("D12", tr("把排查结论同步回工单", "Put the investigation result back into the ticket"), "跟进", "P1", "todo", minutes=190,
           next_step=tr("把结论写进工单并转给值班同事", "write the result into the ticket and hand it to the on-call"),
           watch=[{"type": "jira", "key": "OPS-298"}]),
        mk("D04", tr("评审 API 兼容性变更", "Review an API compatibility change"), "评审", "P2", "todo", minutes=260, who=tr("王五", "Dave"),
           next_step=tr("确认旧客户端还能正常调用", "make sure old clients can still call it"),
           links=["https://github.com/example/app/pull/204"],
           watch=[{"type": "gh_pr", "repo": "example/app", "number": 204}],
           recent=[(tr("王五", "Dave"), tr("改动不大，主要是把可选字段补齐了", "small change, mostly filling in optional fields"), 300)]),
        mk("D14", tr("回复安全问卷里的三个问题", "Answer three questions on the security questionnaire"), "回复", "P1", "todo", minutes=330, who="Erin",
           next_step=tr("补上数据保留期限那一题", "fill in the data-retention question"),
           watch=[{"type": "mail_thread", "subject": tr("安全问卷", "security questionnaire"), "label": tr("安全问卷", "security questionnaire")}]),
        mk("D16", tr("周报模板要不要并进周会纪要", "Fold the weekly report template into the meeting notes?"), "决定", "P2", "todo", minutes=1500,
           next_step=tr("先问一圈大家现在怎么写", "ask around how everyone writes theirs now")),
        mk("D17", tr("补一个失败重试的单元测试", "Add a unit test for retry-on-failure"), "执行", "P1", "todo", minutes=1700,
           next_step=tr("覆盖重试三次仍失败的分支", "cover the branch that fails after three retries"),
           watch=[{"type": "gh_pr", "repo": "example/app", "number": 131}]),
        mk("D18", tr("文档站点改版预览", "Preview the docs site redesign"), "评审", "P2", "todo", minutes=2600, who="Dave",
           next_step=tr("看一遍导航结构", "walk through the navigation")),
        mk("D15", tr("确认告警阈值调整后的效果", "Check alerts after the threshold change"), "跟进", "P2", "todo", minutes=4100,
           next_step=tr("对比调整前后一周的告警条数", "compare alert counts for the week before and after")),
        mk("D02", tr("确认下周发布的时间窗口", "Confirm next week's release window"), "回复", "P1", "waiting", minutes=65, who="Bob",
           due=(now + timedelta(days=6)).strftime("%m-%d"),
           watch=[{"type": "lark_thread", "thread": "demo-thread", "label": tr("发布群", "release chat")}],
           recent=[("Bob", tr("周四晚上这个窗口你们这边 OK 吗？", "Is Thursday evening OK on your side?"), 65),
                   ("Alice", tr("我这边没问题，等运维确认", "Fine by me, waiting on ops"), 61)]),
        mk("D09", tr("季度目标草稿等对方确认", "Quarterly goals draft, waiting on their sign-off"), "决定", "P1", "waiting", minutes=600, who=tr("李雷", "Frank"),
           watch=[{"type": "lark_chat", "chat": "demo-chat", "label": tr("产品群", "product chat")}]),
        mk("D11", tr("第三方依赖升级评估", "Assess a third-party dependency upgrade"), "评审", "P2", "waiting", minutes=1440, who="Dave",
           watch=[{"type": "gh_pr", "repo": "example/app", "number": 211}]),
        mk("D08", tr("补上线清单里缺的回滚步骤", "Add the missing rollback steps to the release checklist"), "执行", "P2", "snoozed", minutes=2880,
           next_step=tr("按上次演练的步骤补一段", "add a section following the last drill")),
        mk("D13", tr("新同事的权限申请", "A new teammate's access request"), "回复", "P2", "done", minutes=5760, who=tr("小林", "Grace"),
           watch=[{"type": "lark_task", "guid": "demo-task", "label": tr("权限申请", "access request")}]),
    ]


# `(标题, 一行理由, actions)` per item — seeded into the `generations` table so
# the 推荐动作 section, the decision panel and the Lark card all show what a
# real `dbox think` would have produced, without calling a model to render docs.
_DEMO_GENERATIONS: dict[str, tuple[str, list[tuple[str, str, list[dict[str, Any]]]]]] = {
    "D01": (tr("校验脚本跑完两项，第三项还在比对；差异集中在昨晚 22:00 之后的记录", "two of three checks done, the third still comparing; the diff is all after 22:00 last night"), [
        (tr("把 3 条差异整理好发群里", "write up the 3 differences and post them"), tr("差异只有 3 条，说清楚就能继续推进", "only 3 differences; explaining them unblocks the rest"),
         [{"type": "reply", "text": tr("预发布比生产少 3 条昨晚 22:00 后的记录，明细见附件", "staging has 3 fewer rows than production, all after 22:00 last night; details attached"), "to": "Alice"}]),
        (tr("重跑一次校验确认不是时间差", "re-run the check to rule out timing"), tr("抓取时间差也会造成同样的差异，先排掉", "a capture-time gap would produce the same diff; rule it out first"),
         [{"type": "run", "text": tr("重跑校验脚本并对比两次结果", "re-run the check script and compare both runs")}]),
        (tr("标记等对方确认", "mark as waiting on their confirmation"), tr("要对方先确认口径才能继续", "they must agree on the definition before we continue"),
         [{"type": "status", "to": "waiting"}]),
    ]),
    "D03": (tr("两种选择都能工作，差别只在线上噪音和排查成本", "either works; the difference is log noise vs. debugging cost"), [
        (tr("默认 info，debug 按需开", "default info, debug when needed"), tr("线上噪音最小，排查时仍能临时打开", "least noise in production, still switchable when debugging"),
         [{"type": "note", "text": tr("默认 info，debug 由环境变量临时开启", "default info; debug via an environment variable when needed")}]),
        (tr("预发布 debug，生产 info", "debug on staging, info on production"), tr("预发布保留细节，生产保持干净", "keep detail on staging, keep production clean"),
         [{"type": "note", "text": tr("预发布 debug、生产 info", "debug on staging, info on production")}]),
        (tr("先统一 debug，两周后再收", "debug everywhere for two weeks, then dial down"), tr("新服务头两周排查更重要", "debugging matters more in a new service's first weeks"),
         [{"type": "snooze", "text": "14d"}]),
    ]),
    "D06": (tr("客户问的是导出字段顺序能否固定，现有实现按字段名排序", "the customer asks whether the export column order can be fixed; today it sorts by name"), [
        (tr("回复可以固定，下版本支持", "reply: yes, fixed order in the next release"), tr("实现成本低，给个明确时间点最省事", "cheap to do; a clear date is simplest"),
         [{"type": "reply", "text": tr("可以固定字段顺序，下个版本会带上", "Yes, the column order can be fixed; it ships in the next release"), "to": "Carol"}]),
        (tr("先确认客户要的字段顺序", "first confirm the column order they want"), tr("顺序没说清楚，做完可能还要返工", "the order isn't specified; we might redo it"),
         [{"type": "reply", "text": tr("方便发一份你们期望的字段顺序吗？", "Could you send the column order you expect?"), "to": "Carol"}]),
        (tr("转给负责导出的同事", "hand it to whoever owns exports"), tr("这块不在我这边", "this isn't mine"),
         [{"type": "status", "to": "waiting"}]),
    ]),
    "D07": (tr("最近 3 次超时都卡在同一个外部接口的调用上", "the last 3 timeouts all hung on the same external API call"), [
        (tr("把超时调到 10 分钟再跑一次", "raise the timeout to 10 minutes and run again"), tr("先确认是慢还是卡死，代价最小", "find out slow vs. stuck at the lowest cost"),
         [{"type": "run", "text": tr("超时调到 600s 重跑定时任务", "re-run the nightly job with a 600s timeout")}]),
        (tr("先看日志确认卡在哪一步", "read the logs to see which step hangs"), tr("日志里已经有分步耗时", "the logs already have per-step timings"),
         [{"type": "note", "text": tr("先看分步耗时日志", "read the per-step timing logs first")}]),
        (tr("暂缓到明天再看", "snooze until tomorrow"), tr("今天没有人能跟进这件事", "nobody can follow up today"),
         [{"type": "snooze", "text": "1d"}]),
    ]),
    "D12": (tr("排查结论已经有了，只差写回工单并指派值班同事", "the conclusion is in; it only needs to go into the ticket and to the on-call"), [
        (tr("把结论写进工单并转值班", "write it into the ticket and hand it to the on-call"), tr("结论已经确定，直接落单", "the conclusion is settled; just file it"),
         [{"type": "next", "text": tr("写进工单并指派值班同事", "file it in the ticket and assign the on-call")}]),
        (tr("先问一句值班是谁", "ask who is on call first"), tr("指派错人会来回转一圈", "assigning the wrong person bounces it around"),
         [{"type": "note", "text": tr("确认本周值班", "confirm this week's on-call")}]),
        (tr("自己留着明天处理", "keep it and do it tomorrow"), tr("今天没时间写完整结论", "no time today to write the full conclusion"),
         [{"type": "snooze", "text": "1d"}]),
    ]),
    "D02": (tr("对方问的是周四晚上的窗口，运维还没回复", "they asked about Thursday evening; ops hasn't confirmed yet"), [
        (tr("回复周四晚上可以", "reply that Thursday evening works"), tr("两边时间都对得上", "the times line up on both sides"),
         [{"type": "reply", "text": tr("周四晚上我们这边可以", "Thursday evening works for us"), "to": "Bob"}]),
        (tr("先等运维确认再回", "wait for ops before replying"), tr("运维没点头，答了也可能改", "ops hasn't agreed; an answer now may change"),
         [{"type": "status", "to": "waiting"}]),
        (tr("提议改到周五", "suggest Friday instead"), tr("周四还有另一个变更", "there's another change on Thursday"),
         [{"type": "reply", "text": tr("周四晚上有别的变更，周五可以吗？", "There's another change Thursday evening; does Friday work?"), "to": "Bob"}]),
    ]),
}

# `(步骤名, 距今秒数)` written into the in-flight run's JSONL log, which is what
# the 详情面板 renders as its ✓/⠹/○ step list.
_DEMO_RUN_STEPS = (
    ("started", 134),
    (tr("读取事项上下文与最近消息", "read the item context and recent messages"), 118),
    (tr("对照预发布与生产的汇总数字", "compare staging and production totals"), 74),
    (tr("逐条核对差异明细", "check the diff line by line"), 29),
)

# Interaction counts per hour for the last 10 hours, oldest first — the header's
# 今日活动柱 (▁▂▃▅▇) and its `N 动作 · M 决策` counters are computed from these.
_DEMO_ACTIVITY = (1, 2, 3, 5, 7, 6, 3, 2, 4, 5)


def _seed_runs(conn, data_dir: Path, now: datetime) -> None:
    """Three shapes of run, because each one drives a different part of the UI:
    in flight (执行中 spinner + progress + step list), finished-but-unread
    (● 新报告 pill and the report screen), and failed (✗ 执行失败 + 上次失败原因).
    D01 also gets an older finished run so the header's progress bar has a real
    median to estimate against instead of showing 0%."""
    conn.execute(
        "INSERT INTO runs (item_id, instruction, status, started_at, finished_at, model, report_json, consumed) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
        ("D01", tr("核对两边的汇总数字", "compare the totals on both sides"), db_mod.RUN_DONE, _stamp(now, hours=26),
         _stamp(now, hours=26, minutes=-4), "model-a", tr("上一轮校验两边一致。", "last run: both sides matched.")),
    )
    conn.execute(
        "INSERT INTO runs (item_id, instruction, status, started_at, model) VALUES (?, ?, ?, ?, ?)",
        ("D10", tr("整理周会纪要", "write up the meeting notes"), db_mod.RUN_RUNNING, _stamp(now, seconds=48), "model-a"),
    )
    # Inserted last so it is the newest run in flight, i.e. the one the header
    # reports on: D01 is also the only item with a finished run behind it, so
    # this is the one whose progress bar can show a real estimate.
    cur = conn.execute(
        "INSERT INTO runs (item_id, instruction, status, started_at, model) VALUES (?, ?, ?, ?, ?)",
        ("D01", tr("核对两边的汇总数字", "compare the totals on both sides"), db_mod.RUN_RUNNING, _stamp(now, seconds=134), "model-a"),
    )
    running_id = int(cur.lastrowid)
    conn.execute(
        "INSERT INTO runs (item_id, instruction, status, started_at, finished_at, model, report_json, consumed) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
        ("D05", tr("确认下线后 24 小时监控无异常", "confirm the 24h after shutdown are clean"), db_mod.RUN_DONE, _stamp(now, minutes=47),
         _stamp(now, minutes=43), "model-a",
         tr("下线后 24 小时内错误率与调用量都在正常区间，没有新的告警，这项跟进可以关掉。", "error rate and call volume stayed normal for 24h with no new alerts; this follow-up can be closed.")),
    )
    conn.execute(
        "INSERT INTO runs (item_id, instruction, status, started_at, finished_at, model, error) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("D07", tr("复现定时任务超时", "reproduce the nightly job timeout"), db_mod.RUN_FAILED, _stamp(now, minutes=99),
         _stamp(now, minutes=95), "model-a", tr("超时被终止", "killed after timeout")),
    )
    conn.commit()

    runs_dir = Path(data_dir) / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"event": name, "at": (now - timedelta(seconds=back)).timestamp()},
                        ensure_ascii=False)
             for name, back in _DEMO_RUN_STEPS]
    (runs_dir / f"{running_id}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _seed_generations(conn, now: datetime) -> None:
    for item_id, (situation, raw_options) in _DEMO_GENERATIONS.items():
        # the shape the engine stores (dbox/engine/agent.py cache_put)
        options = [{"label": title, "why": why, "actions": actions} for title, why, actions in raw_options]
        conn.execute(
            "INSERT INTO generations (item_id, basis_hash, kind, summary, situation, options_json, model, created_at) "
            "VALUES (?, 'demo', 'suggest', ?, ?, ?, 'model-a', ?)",
            (item_id, situation, situation, json.dumps(options, ensure_ascii=False), _stamp(now, minutes=5)))
    conn.commit()


def _seed_events(conn, now: datetime) -> None:
    hours = len(_DEMO_ACTIVITY)
    rows = []
    for index, count in enumerate(_DEMO_ACTIVITY):
        hour_start = (now - timedelta(hours=hours - 1 - index)).replace(minute=0, second=0, microsecond=0)
        for n in range(count):
            # Every third event is a 决策 (option_confirmed), the rest are plain
            # 动作 — that split is what the header's `38 动作 · 12 决策` reports.
            decision = (index + n) % 3 == 0
            occurred = min(hour_start + timedelta(minutes=7 * n + 3), now)
            rows.append((
                "tui", "D01", "执行",
                "option_confirmed" if decision else "item_opened",
                occurred.strftime("%Y-%m-%d %H:%M:%S"),
            ))
    conn.executemany(
        "INSERT INTO interaction_events (surface, item_id, item_kind, event, occurred_at) "
        "VALUES (?, ?, ?, ?, ?)", rows,
    )
    conn.commit()


def _build_demo_env(tmp_dir: Path, now: datetime | None = None):
    """Build a throwaway Store + agent.db under `tmp_dir` from `_demo_items()`,
    plus the runs / generations / interaction events the dashboard reads, so the
    rendered screens show a working inbox rather than an empty one."""
    now = now or datetime.now(_TZ8)
    store = Store(tmp_dir)
    store.save({"version": 1, "items": _demo_items(now),
                "last_refresh": _stamp(now, minutes=4)[:16]})
    conn = db_mod.connect(tmp_dir)
    _seed_runs(conn, Path(tmp_dir), now)
    _seed_generations(conn, now)
    _seed_events(conn, now)
    return store, conn


def _render_demo_assets(out_dir: str | Path, w: int, h: int) -> int:
    """Render the README asset set (`DEMO_ASSETS`) into `out_dir` from the
    built-in demo data. Returns the total overflow count across every frame."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    pairs, custom = _patch_curses_static(w, h)
    overflow_total: list[tuple[int, str]] = []

    with tempfile.TemporaryDirectory(prefix="dbox-demo-") as tmp:
        now = datetime.now(_TZ8)
        store, conn = _build_demo_env(Path(tmp), now)
        cfg = demo_cfg()
        fontset = build_fontset(8, cfg)
        theme_mod.THEME.reset()
        application = app_mod.App(store, conn, cfg)

        def frame(draw: Any) -> Any:
            grid = _new_grid(w, h)
            overflow: list[tuple[int, str]] = []
            _bind_grid(grid, overflow, w, h)
            draw(_FakeWin(grid, overflow, w, h, h, w, 0, 0))
            overflow_total.extend(overflow)
            return _grid_to_image(grid, w, h, pairs, custom, fontset)

        # main.gif — the 轮到我 list, one 150ms animation tick per frame. The
        # drawing clock advances with the animation clock so the run stopwatch
        # and the refresh countdown move with the spinner instead of freezing.
        application.tab = "todo"
        application.sel = 0
        frames = [frame(lambda scr, i=i: application.draw(
            scr, now=i * DEMO_FRAME_MS / 1000.0,
            clock_now=now + timedelta(milliseconds=i * DEMO_FRAME_MS)))
            for i in range(DEMO_GIF_FRAMES)]

        # decision.png — the embedded decision panel on the same selected item.
        application.open_decision()
        decision = frame(lambda scr: application.draw(scr, now=0.45, clock_now=now))
        application.back()

        # splash.png — mid-checklist: logo fully revealed, 3 steps done, 1 spinning.
        splash = frame(lambda scr: application.draw_splash(scr, elapsed=1.1, now=0.3))

        # D01 is the card to illustrate: it has a generation (so the card gets
        # its 一句话说明 and three numbered option buttons) and a watch point
        # (so the 来源 line is a real link rather than 手动添加).
        from dbox.engine import core as engine_core, larkd

        demo_item = next(it for it in store.load()["items"] if it["id"] == "D01")
        latest = db_mod.latest_generation(conn, "D01") or {}
        card = larkd.decision_card(engine_core, demo_item, {
            "summary": latest.get("summary"), "situation": latest.get("situation"),
            "options": [{"label": o["title"], "why": o.get("why")} for o in latest.get("options") or []]})
        conn.close()

    if any(img is None for img in (*frames, decision, splash)):
        print("Pillow not installed, skipping demo render", file=sys.stderr)
        return len(overflow_total)

    frames[0].save(out / "main.gif", save_all=True, append_images=frames[1:],
                   duration=DEMO_FRAME_MS, loop=0, optimize=True)
    decision.save(out / "decision.png")
    splash.save(out / "splash.png")
    try:
        cardshot_mod.render(card, out / "lark-card.png", cfg=cfg)
    except RuntimeError as exc:  # Pillow missing — already reported above
        print(f"card illustration skipped: {exc}", file=sys.stderr)
    return len(overflow_total)


def render_frame(w: int, h: int, mode: str = "main", data_dir: str | Path | None = None,
                 fontset: "FontSet | None" = None):
    """Draw one screen into a fresh grid and rasterize it.

    Returns `(image, overflow, fontset)` — `image` is `None` only when Pillow
    is missing. Kept separate from `main()` so tests can assert on the rendered
    pixels without going through argv and a temp file."""
    grid = _new_grid(w, h)
    overflow: list[tuple[int, str]] = []
    pairs, custom = _patch_curses(grid, overflow, w, h)

    cfg = config_mod.load()
    resolved = paths_mod.resolve_data_dir(str(data_dir) if data_dir is not None else None, cfg)
    store = Store(resolved)
    conn = db_mod.connect(resolved)

    scr = _FakeWin(grid, overflow, w, h, h, w, 0, 0)
    # The patched curses above is what `Theme.setup()` registers its pairs
    # against, and THEME is a process-wide singleton — without the reset a
    # second render in the same process would keep the first render's (now
    # dangling) pair numbers and come out colorless.
    theme_mod.THEME.reset()
    application = app_mod.App(store, conn, cfg)

    if mode == "splash":
        application.draw_splash(scr, elapsed=10.0, now=0.0)
    elif mode == "decision":
        application.open_decision()
        application.draw(scr, now=0.0)
    elif mode == "report":
        application.mode = "report"
        application.draw_report_fullscreen(scr, now=0.0)
    else:
        application.draw(scr, now=0.0)

    fontset = fontset or build_fontset(8, cfg)
    img = _grid_to_image(grid, w, h, pairs, custom, fontset)
    conn.close()
    return img, overflow, fontset


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)

    if args.demo is not None:
        out = args.demo
        w, h = args.width or DEMO_SIZE[0], args.height or DEMO_SIZE[1]
        overflow = _render_demo_assets(out, w, h)
        print("saved", ", ".join(f"{out}/{name}" for name in DEMO_ASSETS), "overflow", overflow)
        return 0

    w, h, out, mode = args.width, args.height, args.out, args.mode
    img, overflow, fontset = render_frame(w, h, mode, args.data)
    if img is None:
        print("Pillow not installed, skipping PNG render", file=sys.stderr)
    else:
        img.save(out)
    print("saved", out, "font", fontset.label, fontset.size, "overflow", len(overflow), overflow[:3])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

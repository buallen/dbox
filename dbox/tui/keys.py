"""Single key-binding table shared by the main loop, the bottom key bar, and `?` help.

"键位只增不改" — this table is the only place bindings are declared; the main
loop (`dbox/tui/app.py`) dispatches by calling `getattr(app, binding.handler)()`,
the key bar renders `label` per binding, and `?` help lists all of them.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import layout


@dataclass(frozen=True)
class KeyBinding:
    keys: str
    label: str
    handler: str
    contexts: tuple[str, ...]


# Bindings follow the legacy `~/bin/dbox` TUI (12-02: 「以前版本里我用熟的命令，
# 请不要随意修改」) with one rule on top: letters are case-insensitive — `D` and
# `d` are the same key (`normalize()`). Where the legacy TUI gave a letter's two
# cases different jobs, Kan chose: r/R = 回复 (the report is read in the
# decision panel, opened with Enter); n/N (记一笔 / 下条新动静) are gone; J/K
# paging became PgDn/PgUp. New keys only take letters the legacy TUI left free:
# `0` (close, the Lark card's 0) and `c` (drop a typed decision).
KEYS: tuple[KeyBinding, ...] = (
    KeyBinding("↵", "决策", "open_decision", ("list",)),
    KeyBinding("↵", "执行", "confirm_option", ("decision",)),
    KeyBinding("1-9", "选项", "choose_option", ("list", "decision")),
    KeyBinding("i", "输入", "freeform", ("list", "decision")),
    KeyBinding("r", "回复", "reply", ("list", "decision")),
    KeyBinding("d", "完成", "mark_done", ("list",)),
    KeyBinding("w", "等对方", "mark_waiting", ("list",)),
    KeyBinding("s", "暂缓", "snooze", ("list",)),
    KeyBinding("t", "轮到我", "restore", ("list",)),
    KeyBinding("0", "关闭此项", "close_item", ("list", "decision")),
    KeyBinding("c", "丢掉输入", "discard_decision", ("decision",)),
    KeyBinding("m", "下一步", "set_next", ("list",)),
    KeyBinding("p", "优先级", "set_priority", ("list",)),
    KeyBinding("e", "截止", "set_due", ("list",)),
    KeyBinding("x", "归档", "toggle_archive", ("list",)),
    KeyBinding("o", "打开", "open_links", ("list",)),
    KeyBinding("a", "新建", "add_item", ("list",)),
    KeyBinding("g", "生成选项", "generate_options", ("list", "decision")),
    KeyBinding("v", "展开", "toggle_expand", ("list",)),
    KeyBinding("u", "刷新", "refresh", ("list", "decision", "report")),
    KeyBinding("b", "托管", "toggle_hosted", ("list", "decision")),
    KeyBinding("Tab", "分类", "next_tab", ("list",)),
    KeyBinding("/", "搜索", "search", ("list",)),
    KeyBinding("?", "帮助", "help", ("list", "decision", "report")),
    KeyBinding("Esc", "返回", "back", ("decision", "report")),
    KeyBinding("q", "退出", "quit", ("list", "decision", "report")),
)

# What the bottom bar shows — the legacy footer's handful plus the daily
# verbs; everything else is in `?` help. Same order as above.
KEYBAR: dict[str, tuple[str, ...]] = {
    "list": ("open_decision", "choose_option", "freeform", "reply", "mark_done", "mark_waiting",
             "snooze", "close_item", "refresh", "toggle_hosted", "next_tab", "search", "help", "quit"),
    "decision": ("confirm_option", "choose_option", "freeform", "reply", "close_item",
                 "discard_decision", "generate_options", "refresh", "help", "back"),
    "report": ("help", "back", "quit"),
}

# Raw key -> handler name, for contexts where that key applies. Used by the main
# loop; separate from KEYS' display `keys` strings ("1-9", "↵") which aren't
# themselves valid dict keys for every raw keypress.
_DISPATCH: dict[str, dict[str, str]] = {
    "list": {
        "KEY_ENTER": "open_decision",
        "\n": "open_decision",
        " ": "open_decision",
        "i": "freeform",
        "r": "reply",
        "d": "mark_done",
        "w": "mark_waiting",
        "s": "snooze",
        "t": "restore",
        "0": "close_item",
        "m": "set_next",
        "p": "set_priority",
        "e": "set_due",
        "x": "toggle_archive",
        "o": "open_links",
        "a": "add_item",
        "g": "generate_options",
        "v": "toggle_expand",
        "u": "refresh",
        "b": "toggle_hosted",
        "\t": "next_tab",
        "]": "next_tab",
        "KEY_BTAB": "prev_tab",
        "[": "prev_tab",
        "/": "search",
        "?": "help",
        "q": "quit",
        "j": "move_down",
        "k": "move_up",
        "KEY_DOWN": "move_down",
        "KEY_UP": "move_up",
        "KEY_NPAGE": "page_down",
        "KEY_PPAGE": "page_up",
        "KEY_HOME": "move_first",
        "KEY_END": "move_last",
        "l": "focus_detail",
        "KEY_RIGHT": "focus_detail",
        "h": "focus_list",
        "KEY_LEFT": "focus_list",
        **{str(n): "choose_option" for n in range(1, 10)},
    },
    "decision": {
        "\n": "confirm_option",
        "KEY_ENTER": "confirm_option",
        " ": "confirm_option",
        "0": "close_item",
        "c": "discard_decision",
        "j": "decision_down",
        "k": "decision_up",
        "KEY_DOWN": "decision_down",
        "KEY_UP": "decision_up",
        "g": "generate_options",
        "i": "freeform",
        "r": "reply",
        "u": "refresh",
        "b": "toggle_hosted",
        "?": "help",
        "q": "quit",
        "\x1b": "back",
        "h": "back",
        "KEY_LEFT": "back",
        "KEY_NPAGE": "decision_page_down",
        "KEY_PPAGE": "decision_page_up",
        **{str(n): "choose_option" for n in range(1, 10)},
    },
    "report": {
        "u": "refresh",
        "j": "report_down",
        "k": "report_up",
        "KEY_DOWN": "report_down",
        "KEY_UP": "report_up",
        " ": "report_page",
        "KEY_NPAGE": "report_page",
        "?": "help",
        "q": "quit",
        "\x1b": "back",
        "h": "back",
        "KEY_LEFT": "back",
    },
    "summary": {
        "q": "back",
        "?": "help",
        "\x1b": "back",
        "\n": "back",
    },
    "help": {
        "q": "quit",
        "?": "back",
        "\x1b": "back",
    },
}


def normalize(key: str) -> str:
    """Letters are case-insensitive: `D` == `d`. Everything else (digits,
    punctuation, named keys like KEY_UP) passes through unchanged."""
    return key.lower() if len(key) == 1 and key.isascii() and key.isalpha() else key


def handler_for(context: str, key: str) -> str | None:
    return _DISPATCH.get(context, {}).get(normalize(key))


def for_context(context: str) -> tuple[KeyBinding, ...]:
    return tuple(k for k in KEYS if context in k.contexts)


def keybar_bindings(context: str) -> tuple[KeyBinding, ...]:
    wanted = KEYBAR.get(context)
    bindings = for_context(context)
    if wanted is None:
        return bindings
    return tuple(b for h in wanted for b in bindings if b.handler == h)


def keybar(context: str, width: int) -> str:
    parts = [f"{k.keys} {k.label}" for k in keybar_bindings(context)]
    text = "  ".join(parts)
    return layout.truncate(text, width)


def keybar_segments(context: str, width: int) -> list[tuple[str, bool]]:
    """`keybar()` split into `(text, is_key)` pieces so the renderer can give
    the key itself a different attribute from its label. Concatenating the
    texts reproduces `keybar(context, width)` exactly, including the truncation
    point, so the two can never disagree about how wide the bar is."""
    bar = keybar(context, width)
    segments: list[tuple[str, bool]] = []
    consumed = 0
    for binding in keybar_bindings(context):
        for piece, is_key in ((binding.keys, True), (" ", False), (binding.label, False), ("  ", False)):
            if consumed >= len(bar):
                return segments
            chunk = bar[consumed:consumed + len(piece)]
            segments.append((chunk, is_key))
            consumed += len(chunk)
    return segments


def help_lines(context: str | None = None) -> list[str]:
    keys = KEYS if context is None else for_context(context)
    return [f"{k.keys:<5} {k.label}" for k in keys]

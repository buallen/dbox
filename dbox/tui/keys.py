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


KEYS: tuple[KeyBinding, ...] = (
    KeyBinding("↵", "决策", "open_decision", ("list",)),
    KeyBinding("R", "报告", "open_report", ("list",)),
    KeyBinding("1-9", "选动作", "choose_option", ("list", "decision")),
    KeyBinding("↵", "执行", "confirm_option", ("decision",)),
    KeyBinding("0", "关闭此项", "close_item", ("list", "decision")),
    KeyBinding("g", "生成选项", "generate_options", ("list", "decision")),
    KeyBinding("i", "写决定", "freeform", ("list", "decision")),
    KeyBinding("d", "完成", "mark_done", ("list",)),
    KeyBinding("w", "等对方", "mark_waiting", ("list",)),
    KeyBinding("s", "暂缓", "snooze", ("list",)),
    KeyBinding("t", "恢复", "restore", ("list",)),
    KeyBinding("r", "刷新", "refresh", ("list",)),
    KeyBinding("Tab", "分类", "next_tab", ("list",)),
    KeyBinding("/", "搜索", "search", ("list",)),
    KeyBinding("N", "下条", "next_unread", ("list",)),
    KeyBinding("?", "帮助", "help", ("list", "decision", "report")),
    KeyBinding("Esc", "返回", "back", ("decision", "report")),
    KeyBinding("q", "退出", "quit", ("list", "decision", "report")),
)

# Raw key -> handler name, for contexts where that key applies. Used by the main
# loop; separate from KEYS' display `keys` strings ("1-9", "↵") which aren't
# themselves valid dict keys for every raw keypress.
_DISPATCH: dict[str, dict[str, str]] = {
    "list": {
        "KEY_ENTER": "open_decision",
        "\n": "open_decision",
        "R": "open_report",
        "g": "generate_options",
        "d": "mark_done",
        "w": "mark_waiting",
        "s": "snooze",
        "i": "freeform",
        "t": "restore",
        "r": "refresh",
        "\t": "next_tab",
        "/": "search",
        "N": "next_unread",
        "?": "help",
        "q": "quit",
        # Not part of KEYS/keybar() — the list panel shows its own "↑↓ jk" hint
        # in its border (see `app.draw_list`) rather than the shared key bar.
        "j": "move_down",
        "k": "move_up",
        "KEY_DOWN": "move_down",
        "KEY_UP": "move_up",
        "0": "close_item",
        **{str(n): "choose_option" for n in range(1, 10)},
    },
    "decision": {
        "\n": "confirm_option",
        "KEY_ENTER": "confirm_option",
        " ": "confirm_option",
        "0": "close_item",
        "j": "decision_down",
        "k": "decision_up",
        "KEY_DOWN": "decision_down",
        "KEY_UP": "decision_up",
        "g": "generate_options",
        "i": "freeform",
        "?": "help",
        "q": "quit",
        "\x1b": "back",
        **{str(n): "choose_option" for n in range(1, 10)},
    },
    "report": {
        "j": "report_down",
        "k": "report_up",
        "KEY_DOWN": "report_down",
        "KEY_UP": "report_up",
        " ": "report_page",
        "KEY_NPAGE": "report_page",
        "?": "help",
        "q": "quit",
        "\x1b": "back",
    },
    "help": {
        "q": "quit",
        "\x1b": "back",
    },
}


def handler_for(context: str, key: str) -> str | None:
    return _DISPATCH.get(context, {}).get(key)


def for_context(context: str) -> tuple[KeyBinding, ...]:
    return tuple(k for k in KEYS if context in k.contexts)


def keybar(context: str, width: int) -> str:
    parts = [f"{k.keys} {k.label}" for k in for_context(context)]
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
    for binding in for_context(context):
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

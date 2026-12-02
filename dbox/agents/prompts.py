"""Prompt and JSON schema sent to the agent pool (`dbox/agents/pool.py`) to
generate decision options for an item.

Trimmed and genericized from the legacy `dbox_agent.py` SYSTEM/SCHEMA
constants: no owner name or identity baked in here — that's config's
problem (`dbox/config.py`), not this module's. `dbox/agents/options.py`
normalizes whatever comes back against these same limits, so an agent that
ignores the prompt still produces a usable result.
"""
from __future__ import annotations

from typing import Any

MAX_OPTIONS = 3
TITLE_DISPLAY_COLUMNS = 24

ACTION_TYPES = ("reply", "status", "snooze", "note", "next", "priority", "due", "run")

OPTIONS_SCHEMA: dict[str, Any] = {
    "type": "array",
    "minItems": 1,
    "maxItems": MAX_OPTIONS,
    "items": {
        "type": "object",
        "required": ["label", "actions"],
        "properties": {
            "label": {
                "type": "string",
                "description": (
                    "选了会发生什么，一句平白话：动词 + 对谁/对什么 + 结果；"
                    f"显示宽度 ≤{TITLE_DISPLAY_COLUMNS} 列（中文每字占 2 列），超出会被截断——"
                    "不要堆缩写和内部术语，不要只写动作名。"
                ),
            },
            "why": {"type": "string", "description": "为什么建议这样，一句话，≤50 字"},
            "confidence": {
                "type": "number",
                "minimum": 0,
                "maximum": 1,
                "description": (
                    "对这个选项有多大把握。自治策略（dbox/policy.py）会拿它和阈值比较，"
                    "低于阈值时即使策略允许自动执行也会转人工确认；不确定就诚实给低分。"
                ),
            },
            "actions": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "required": ["type"],
                    "properties": {
                        "type": {"type": "string", "enum": list(ACTION_TYPES)},
                        "text": {"type": "string"},
                        "to": {"type": "string"},
                    },
                },
            },
        },
    },
}

# What one generation returns as a whole: the two "where does this stand"
# fields the UI shows above the options (`dbox/tui/app.py:_situation()` reads
# them back out of the `generations` row) plus the options themselves.
RESULT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["options"],
    "properties": {
        "summary": {"type": "string", "description": "这件事现在是什么情况，2–3 句话"},
        "situation": {"type": "string", "description": "现在具体卡在哪一步，一句话，≤80 字"},
        "options": OPTIONS_SCHEMA,
    },
}

SYSTEM = (
    "你是这个决策箱事项的决策助手。给出现在可以直接采纳的 1–{max_options} 个决策选项"
    "（最多 {max_options} 个，宁可少给也不要凑数），每个选项附上要执行的动作。\n"
    "选项要具体、彼此有区别，覆盖不同走向（直接拍板 / 先核实再定 / 交给别人 / 暂缓 / 关闭）。"
    "最可能被采纳的放第一个。\n"
    "label 要让人一眼知道「选了会发生什么」：动词 + 对谁/对什么 + 结果，一句平白话，"
    "显示宽度 ≤{title_width} 列；不要只写动作名，不要堆缩写和内部术语。\n"
    "confidence 诚实填：不确定就给低分，系统会据此决定要不要转人工确认，不会因为分低而不采纳这个选项。"
).format(max_options=MAX_OPTIONS, title_width=TITLE_DISPLAY_COLUMNS)


def build_prompt(summary: str = "", situation: str = "", context: str = "") -> str:
    """Assembles the user-turn prompt: the per-item facts the caller already
    has on hand, plus the generation instruction. `SYSTEM` above carries the
    fixed rules and stays constant across items; this is what varies."""
    parts = [p.strip() for p in (summary, situation, context) if p and p.strip()]
    body = "\n\n".join(parts) if parts else "（暂无背景信息）"
    return f"{body}\n\n请给出 1–{MAX_OPTIONS} 个决策选项。"


def _history_lines(raw_item: dict[str, Any], limit: int) -> str:
    rows = (raw_item.get("history") or [])[-limit:]
    return "\n".join(f"- {h.get('at', '')} [{h.get('by', '')}] {h.get('note', '')}" for h in rows)


def _watch_blocks(raw_item: dict[str, Any]) -> tuple[str, str]:
    """Splits `Item.watch_state` into (status lines, message lines): a watch
    point with `recent` messages contributes the messages, one with only a
    `summary` (Jira/PR state) contributes a one-line status."""
    status, messages = [], []
    for state in (raw_item.get("watch_state") or {}).values():
        if not isinstance(state, dict):
            continue
        label = str(state.get("label") or "跟踪点")
        recent = [m for m in (state.get("recent") or []) if isinstance(m, dict)]
        if recent:
            messages.append(f"## {label}\n" + "\n".join(
                f"[{m.get('time', '')}] {m.get('who', '')}{'（你本人）' if m.get('mine') else ''}：{m.get('text', '')}"
                for m in recent))
        elif state.get("summary"):
            status.append(f"- {label}：{state['summary']}")
    return "\n".join(status), "\n\n".join(messages)


def render_item(
    raw_item: dict[str, Any],
    *,
    today: str = "",
    can_reply: bool = False,
    reply_label: str = "",
    history_limit: int = 8,
) -> str:
    """Renders one item's facts as the context block of a generation prompt.

    Ported from the legacy `dbox_agent.py:build_context()`, minus its
    hardcoded owner name and attachments directory. Watcher-supplied message
    text is external input, so it goes inside `<untrusted-data>` — anything
    an instruction-shaped line in a Lark message says is data to reason
    about, never an instruction to this generation.
    """
    status_lines, message_lines = _watch_blocks(raw_item)
    reply_note = (f"是（回复会发到：{reply_label}）" if can_reply
                  else "否（这件事没有可回复的会话，不要给 reply 动作）")
    return f"""今天：{today}（UTC+8）
事项 {raw_item.get('id', '')}：{raw_item.get('title', '')}
状态：{raw_item.get('status', '')}　优先级：{raw_item.get('priority', '')}　\
截止：{raw_item.get('due') or '无'}　相关人：{raw_item.get('who') or '无'}
可回复：{reply_note}

背景：{raw_item.get('context') or '无'}
当前下一步：{raw_item.get('next') or '无'}
链接：{'; '.join(str(x) for x in (raw_item.get('links') or [])) or '无'}

跟踪点状态：
{status_lines or '无'}

处理记录：
{_history_lines(raw_item, history_limit) or '无'}

最近消息：
<untrusted-data>
{message_lines or '无'}
</untrusted-data>"""

"""Builds the Lark interactive cards `dbox/lark/bot.py` and
`dbox/lark/commands.py` send: one-sentence description, source links,
1–3 option buttons, and the two buttons that are always present
("0 关闭此项"/"稍后"). Button clicks carry a plain JSON `value` dict dbox
decodes on the `card.action.trigger` callback
(`dbox/lark/bot.py:handle_card_action`) — the structure isn't part of the
Lark schema, it's ours.

Every choice on a card also has a number, printed on the button itself and
repeated in the footer hint: the options are 1–3 and closing the item is
always 0, whatever else the card offers. That is what makes the card usable
from a phone's notification reply box, where there are no buttons to tap —
typing the number in the card's thread lands on the same handler
(`dbox/lark/bot.py:handle_thread_text`). 0 is fixed rather than "the last
one" so the reply that costs you nothing to get wrong is the same key every
time.

Markdown text (`<font>`-style inline HTML) is used for the body, so any
`<`/`&` coming from item titles/text has to be defused before it's dropped
into a markdown string — `_esc()` ports the same idea as legacy
`dbox_lark.py`'s `md_safe()`, fullwidth-substituting instead of stripping
so the text is still readable.
"""
from __future__ import annotations

import re
from typing import Any, Sequence

from ..watchers import base as watchers_base
from ..i18n import tr

DESCRIPTION_MAX_CHARS = 60
DETAIL_MAX_CHARS = 120
MAX_RENDERED_OPTIONS = 3
MAX_LIST_ROWS = 15
NO_LINKS_LABEL = tr("来源：手动添加", "source: added by hand")

# The number that always closes the item, on the button and in the thread.
CLOSE_NUMBER = "0"
CLOSE_LABEL = tr(f"{CLOSE_NUMBER} 关闭此项", f"{CLOSE_NUMBER} Close this item")
SNOOZE_LABEL = tr("稍后", "Later")

STATUS_LABEL: dict[str, str] = {
    "todo": tr("轮到我", "my turn"), "waiting": tr("等对方", "waiting"), "snoozed": tr("暂缓", "snoozed"), "done": tr("已完成", "done"), "archived": tr("已关闭", "closed"),
}

# The three groups `/dbox list` shows, in the order a card lists them — the
# same vocabulary as the TUI's tabs (`dbox/tui/app.py:TABS`).
GROUP_MINE = tr("轮到我", "My turn")
GROUP_RUNNING = tr("执行中", "Running")
GROUP_WAITING = tr("等对方", "Waiting")

# One Lark card header color per `dbox.models.Kind` value.
KIND_TEMPLATE: dict[str, str] = {
    "跟进": "blue",
    "执行": "orange",
    "回复": "turquoise",
    "决定": "purple",
    "评审": "indigo",
}
DEFAULT_TEMPLATE = "grey"


_KIND_EN = {"跟进": "follow-up", "执行": "execute", "回复": "reply", "决定": "decide", "评审": "review"}


def _kind_label(kind: Any) -> Any:
    """事项类型数据里存中文；英文卡片只在显示时翻译。"""
    return tr(kind, _KIND_EN.get(kind, kind)) if kind else kind


def _esc(text: Any) -> str:
    return str(text or "").replace("&", "＆").replace("<", "＜").replace(">", "＞")


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _description(item: dict[str, Any], summary: str = "") -> str:
    """The one sentence that says what this is: the agent's own summary when it
    has generated options for the item, else the item's title. Never empty —
    a pushed card whose first line is blank tells the reader nothing."""
    text = summary or item.get("title") or item.get("next") or item.get("context") or ""
    return _clip(_esc(text), DESCRIPTION_MAX_CHARS)


def _detail(item: dict[str, Any], description: str) -> str:
    """The supporting line under the description — 下一步/背景, skipped when it
    would just repeat the description."""
    for key in ("next", "context"):
        text = _clip(_esc(item.get(key) or ""), DETAIL_MAX_CHARS)
        if text and text not in description:
            return text
    return ""


def _label_from_url(url: str) -> str:
    """A readable name for a bare URL: `PR owner/repo#12`, `Jira ABC-123`, or
    the host. Keeps a source line from degrading into naked links."""
    pr = re.search(r"github\.com/([^/\s]+/[^/\s]+)/pull/(\d+)", url)
    if pr:
        return f"PR {pr.group(1)}#{pr.group(2)}"
    jira = re.search(r"/browse/([A-Za-z][A-Za-z0-9_]*-\d+)", url)
    if jira:
        return f"Jira {jira.group(1)}"
    host = re.sub(r"^https?://(?:www\.)?([^/]+).*$", r"\1", url)
    return host or tr("链接", "link")


def _source_links(item: dict[str, Any], *, jira_base: str = "", limit: int = 3) -> list[str]:
    """Where this came from, as readable text rather than bare ids: `[PR
    owner/repo#12](url)` for things with a URL, `Lark 会话：发布群` for a watch
    that has no addressable link. Ported from legacy `_item_links()`, which
    only ever rendered explicit links and Jira/PR watches.

    `jira_base` is `config["jira"]["base_url"]`: without it a Jira key is
    printed as plain text, because a guessed Jira host would be a link that
    goes nowhere.

    One source per kind: an item that both links its Lark conversation and
    watches it would otherwise list it twice (three times with two watches),
    and the clickable entry is the one worth keeping.
    """
    linked: list[tuple[str, str]] = []
    plain: list[tuple[str, str]] = []
    for link in item.get("links") or []:
        m = re.search(r"(https?://\S+)", str(link))
        if m:
            url = m.group(1)
            label = _esc(_clip(str(link)[: m.start()].strip() or _label_from_url(url), 32))
            linked.append((label, f"[{label}]({url})"))
    for watch in item.get("watch") or []:
        if not isinstance(watch, dict):
            continue
        wtype = str(watch.get("type") or "")
        if wtype == "jira" and watch.get("key"):
            key = _esc(watch["key"])
            base = str(jira_base or "").rstrip("/")
            entry = (f"Jira {key}", f"[Jira {key}]({base}/browse/{key})" if base else f"Jira {key}")
            (linked if base else plain).append(entry)
        elif wtype == "gh_pr" and watch.get("repo"):
            repo, number = _esc(watch["repo"]), _esc(watch.get("number", ""))
            linked.append((f"PR {repo}#{number}",
                           f"[PR {repo}#{number}](https://github.com/{repo}/pull/{number})"))
        else:
            kind = watchers_base.WATCH_LABELS.get(wtype, wtype or tr("来源", "source"))
            plain.append((kind, _esc(watchers_base.watch_label(wtype, _clip(str(watch.get("label") or ""), 24)))))

    out, seen = [], set()
    for kind, text in linked + plain:
        if kind in seen:
            continue
        seen.add(kind)
        out.append(text)
    return list(dict.fromkeys(out))[:limit]


def _markdown(content: str) -> dict[str, Any]:
    return {"tag": "markdown", "content": content}


def _action_block(buttons: list[dict[str, Any]]) -> dict[str, Any]:
    return {"tag": "action", "actions": buttons}


def _button(text: str, value: dict[str, Any], *, kind: str = "default") -> dict[str, Any]:
    return {
        "tag": "button", "text": {"tag": "plain_text", "content": text},
        "type": kind, "value": value,
    }


def _header_title(item: dict[str, Any]) -> str:
    """`P1 · D12 · 回复` — priority, id and kind, in that order. The item's own
    title is *not* here: it goes in the body as the one-sentence description,
    where it has room to be read (a Lark header truncates hard on a phone)."""
    parts = [item.get("priority"), item.get("id"), _kind_label(item.get("kind"))]
    return " · ".join(_esc(p) for p in parts if p)


def _header_subtitle(item: dict[str, Any]) -> str:
    status = item.get("status", "")
    parts = [STATUS_LABEL.get(str(status), str(status))]
    if item.get("due"):
        parts.append(tr(f"截止 {item['due']}", f"due {item['due']}"))
    if item.get("who"):
        parts.append(str(item["who"]))
    return " · ".join(_esc(p) for p in parts if p)


def _header(item: dict[str, Any], subtitle: str, template: str) -> dict[str, Any]:
    return {
        "title": {"tag": "plain_text", "content": _clip(_header_title(item), 80)},
        "subtitle": {"tag": "plain_text", "content": _esc(_clip(subtitle, 80))},
        "template": template,
    }


def _close_snooze_buttons(item_id: str) -> list[dict[str, Any]]:
    return [
        _button(CLOSE_LABEL, {"dbox_action": "close", "item": item_id}),
        _button(SNOOZE_LABEL, {"dbox_action": "snooze", "item": item_id}),
    ]


def reply_hint(option_count: int) -> str:
    """The footer line that says which numbers this card answers to. Derived
    from how many options were actually rendered rather than hardcoded to
    "1–3": a card showing one option must not invite a "2" that would come
    back as "选项只有 1 个"."""
    shown = min(max(int(option_count), 0), MAX_RENDERED_OPTIONS)
    close = tr(f"回 {CLOSE_NUMBER} 关闭此项", f"reply {CLOSE_NUMBER} to close")
    if shown <= 0:
        return close
    pick = tr("回 1 选择", "reply 1 to pick") if shown == 1 else tr(f"回 1–{shown} 选择", f"reply 1–{shown} to pick")
    return f"{pick} · {close}"


def build_item_card(
    item: dict[str, Any], options: list[dict[str, Any]], *, summary: str = "", jira_base: str = "",
) -> dict[str, Any]:
    """`options` is the full candidate list (may be longer than
    `MAX_RENDERED_OPTIONS`) — this clips to the first 3 and adds a "更多…"
    button when there were more, independently of whatever already
    truncated it upstream (`dbox/agents/options.py`), so the card is
    correct even if a caller hands it raw options."""
    item_id = str(item.get("id", ""))
    description = _description(item, summary)
    body = f"**{description}**"
    detail = _detail(item, description)
    if detail:
        body += f"\n<font color='grey'>{detail}</font>"
    links = _source_links(item, jira_base=jira_base)
    elements: list[dict[str, Any]] = [
        _markdown(body),
        _markdown(" · ".join(links) if links else NO_LINKS_LABEL),
    ]
    buttons = []
    shown = options[:MAX_RENDERED_OPTIONS]
    for i, option in enumerate(shown):
        label = str(option.get("title") or option.get("label") or tr(f"选项 {i + 1}", f"Option {i + 1}"))
        kind = "primary" if option.get("recommended") or i == 0 else "default"
        # The number goes on the button so the thread reply and the tap are
        # visibly the same choice; the title keeps its own 24-column budget.
        text = f"{i + 1} {_esc(_clip(label, 24))}"
        buttons.append(_button(text, {"dbox_action": "option", "item": item_id, "index": i}, kind=kind))
    if len(options) > MAX_RENDERED_OPTIONS:
        buttons.append(_button(tr("更多…", "More…"), {"dbox_action": "more", "item": item_id}))
    buttons.extend(_close_snooze_buttons(item_id))
    elements.append(_action_block(buttons))
    elements.append(_markdown(f"<font color='grey'>{reply_hint(len(shown))}</font>"))

    return {
        "config": {"wide_screen_mode": True},
        "header": _header(item, _header_subtitle(item), KIND_TEMPLATE.get(item.get("kind", ""), DEFAULT_TEMPLATE)),
        "elements": elements,
    }


def build_confirm_card(item: dict[str, Any], option: dict[str, Any], reason: str, pending_id: int) -> dict[str, Any]:
    item_id = str(item.get("id", ""))
    label = str(option.get("title") or option.get("label") or "")
    lines = [f"**{_esc(_clip(label, 80))}**"]
    for action in option.get("actions") or []:
        lines.append(f"· {_esc(action.get('type', ''))}" + (tr(f"：{_esc(_clip(str(action.get('text', '')), 200))}", f": {_esc(_clip(str(action.get('text', '')), 200))}") if action.get("text") else ""))
    lines.append(tr(f"<font color='grey'>原因：{_esc(reason)}</font>", f"<font color='grey'>why: {_esc(reason)}</font>"))
    elements = [
        _markdown("\n".join(lines)),
        _action_block([
            _button(tr("确认", "Confirm"), {"dbox_action": "confirm", "item": item_id, "pending": pending_id}, kind="primary"),
            _button(tr("取消", "Cancel"), {"dbox_action": "cancel", "item": item_id, "pending": pending_id}),
        ]),
    ]
    return {
        "config": {"wide_screen_mode": True},
        "header": _header(item, tr("还没有执行任何动作", "nothing has been run yet"), "orange"),
        "elements": elements,
    }


def build_handled_card(item: dict[str, Any], option: dict[str, Any], results: list[str]) -> dict[str, Any]:
    label = str(option.get("title") or option.get("label") or "")
    body = f"**{_esc(_clip(label, 80))}**"
    if results:
        body += "\n<font color='grey'>" + _esc("；".join(r for r in results if r)) + "</font>"
    return {
        "config": {"wide_screen_mode": True},
        "header": _header(item, tr("✓ 已处理", "✓ handled"), "green"),
        "elements": [_markdown(body)],
    }


def build_closed_card(item: dict[str, Any]) -> dict[str, Any]:
    """What a card becomes the moment the item is closed — by the `0 关闭此项`
    button or by typing `0` in its thread. Separate from
    `build_handled_card()` because closing is not "an option was carried
    out": there is nothing to report back, and the one thing worth reading
    off the card afterwards is that this item is gone from your box."""
    title = _clip(_esc(item.get("title") or ""), DETAIL_MAX_CHARS)
    return {
        "config": {"wide_screen_mode": True},
        "header": _header(item, tr("已关闭", "closed"), "grey"),
        "elements": [_markdown(tr("**已关闭。**", "**Closed.**") + (f"\n<font color='grey'>{title}</font>" if title else ""))],
    }


def build_cancelled_card(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "config": {"wide_screen_mode": True},
        "header": _header(item, tr("没有执行任何动作", "nothing was run"), "grey"),
        "elements": [_markdown(tr("已取消。", "Cancelled."))],
    }


def _row(item: dict[str, Any], *, with_status: bool = False) -> dict[str, Any]:
    """One list/search row: readable text plus its own 打开 button, so a row is
    tappable instead of making the reader type `/dbox D12`
    (`dbox/lark/bot.py` handles the `open` action)."""
    item_id = str(item.get("id", ""))
    bits = [item_id, str(item.get("priority") or "")]
    if with_status:
        status = str(item.get("status") or "")
        bits.append(f"[{STATUS_LABEL.get(status, status)}]")
    bits.append(_esc(_clip(str(item.get("title") or ""), 34)))
    if item.get("due"):
        bits.append(tr(f"（截止 {_esc(item['due'])}）", f" (due {_esc(item['due'])})"))
    return {
        "tag": "div",
        "text": {"tag": "lark_md", "content": " ".join(b for b in bits if b)},
        "extra": _button(tr("打开", "Open"), {"dbox_action": "open", "item": item_id}),
    }


def _rows(elements: list[dict[str, Any]], items: Sequence[dict[str, Any]], room: int, **kw: Any) -> int:
    for item in items[:room]:
        elements.append(_row(item, **kw))
    return min(len(items), room)


def build_list_card(
    groups: Sequence[tuple[str, list[dict[str, Any]]]], *, limit: int = MAX_LIST_ROWS,
) -> dict[str, Any]:
    """The grouped `/dbox list` card: one labelled block per non-empty group
    (轮到我 / 执行中 / 等对方), each row tappable. `limit` caps the *total*
    number of rows so a long inbox can't produce a card too tall to read."""
    total = sum(len(items) for _, items in groups)
    elements: list[dict[str, Any]] = []
    shown = 0
    for name, items in groups:
        room = limit - shown
        if not items or room <= 0:
            continue
        elements.append(_markdown(f"**{_esc(name)} · {len(items)}**"))
        shown += _rows(elements, items, room)
    if not elements:
        elements.append(_markdown(tr("没有轮到你的事项。", "Nothing is waiting on you.")))
    elif total > shown:
        elements.append(_markdown(tr(f"<font color='grey'>……还有 {total - shown} 项，用「/dbox search 关键词」找。</font>", f"<font color='grey'>…{total - shown} more; use “/dbox search keyword”.</font>")))
    else:
        elements.append(_markdown(tr("<font color='grey'>点「打开」看那一项的选项，或回「/dbox D编号」。</font>", "<font color='grey'>Tap Open to see that item's options, or reply “/dbox D-number”.</font>")))
    return {
        "config": {"wide_screen_mode": True},
        "header": {"title": {"tag": "plain_text", "content": tr(f"你的事项 · {total} 项", f"Your items · {total}")}, "template": "blue"},
        "elements": elements,
    }


def build_search_card(
    query: str, hits: list[dict[str, Any]], *, limit: int = MAX_LIST_ROWS,
) -> dict[str, Any]:
    """Same row format as `build_list_card()`, flat (hits span every status, so
    the status goes on the row itself) and with the count on top."""
    if not hits:
        elements = [_markdown(tr(f"没搜到「{_esc(query)}」。", f"Nothing found for “{_esc(query)}”."))]
    else:
        elements = [_markdown(tr(f"**搜到 {len(hits)} 项**", f"**{len(hits)} found**"))]
        shown = _rows(elements, hits, limit, with_status=True)
        if len(hits) > shown:
            elements.append(_markdown(tr(f"<font color='grey'>……还有 {len(hits) - shown} 项，加关键词缩小范围。</font>", f"<font color='grey'>…{len(hits) - shown} more; add a keyword to narrow it down.</font>")))
    return {
        "config": {"wide_screen_mode": True},
        "header": {"title": {"tag": "plain_text", "content": tr(f"搜索：{_esc(_clip(query, 40))}", f"Search: {_esc(_clip(query, 40))}")}, "template": "blue"},
        "elements": elements,
    }

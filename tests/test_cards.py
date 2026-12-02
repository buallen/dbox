import json

import pytest

from dbox.lark import cards

ITEM = {
    "id": "D01", "title": "核对发布清单", "kind": "跟进", "priority": "P1", "status": "todo",
    "next": "", "links": [], "watch": [],
}


def _options(n=1):
    return [{"title": f"选项{i}", "recommended": i == 0, "actions": []} for i in range(n)]


def _texts(card) -> list[str]:
    """Every piece of text a card renders, whether it sits in a markdown block
    or in a `div` row (`cards._row()`)."""
    out = []
    for element in card["elements"]:
        if element.get("tag") == "markdown":
            out.append(element["content"])
        elif element.get("tag") == "div":
            out.append(element["text"]["content"])
    return out


@pytest.mark.parametrize("kind", ["跟进", "执行", "回复", "决定", "评审"])
def test_item_card_uses_the_kind_template(kind: str) -> None:
    item = dict(ITEM, kind=kind)
    card = cards.build_item_card(item, _options())
    assert card["header"]["template"] == cards.KIND_TEMPLATE[kind]
    # must always be valid JSON regardless of kind
    json.dumps(card, ensure_ascii=False)


def test_item_with_no_links_shows_manual_source_label() -> None:
    card = cards.build_item_card(ITEM, _options())
    assert any(cards.NO_LINKS_LABEL in t for t in _texts(card))


def test_item_with_links_shows_them_instead_of_manual_label() -> None:
    item = dict(ITEM, links=["Lark 话题 https://example.com/thread/1"])
    card = cards.build_item_card(item, _options())
    assert not any(cards.NO_LINKS_LABEL in t for t in _texts(card))
    assert any("example.com" in t for t in _texts(card))


def test_header_title_is_priority_id_kind_and_the_body_carries_the_title() -> None:
    card = cards.build_item_card(ITEM, _options())
    assert card["header"]["title"]["content"] == "P1 · D01 · 跟进"
    assert card["header"]["subtitle"]["content"] == "轮到我"
    assert ITEM["title"] in _texts(card)[0]


def test_description_prefers_the_agent_summary_and_stays_within_60_chars() -> None:
    item = dict(ITEM, next="一" * 80)
    card = cards.build_item_card(item, _options(), summary="二" * 80)
    first = _texts(card)[0]
    description = first.split("\n")[0].strip("*")
    assert description.startswith("二")
    assert len(description) <= cards.DESCRIPTION_MAX_CHARS


def test_watch_without_a_url_is_shown_as_readable_text_not_an_id() -> None:
    item = dict(ITEM, watch=[{"type": "lark_chat", "chat": "oc_fake_chat_id", "label": "发布群"}])
    sources = _texts(cards.build_item_card(item, _options()))[1]
    assert sources == "Lark 会话：发布群"
    assert "oc_fake" not in sources


def test_pr_and_jira_watches_render_as_readable_links() -> None:
    item = dict(ITEM, watch=[{"type": "gh_pr", "repo": "owner/repo", "number": 12},
                              {"type": "jira", "key": "ABC-1"}])
    sources = _texts(cards.build_item_card(item, _options(), jira_base="https://example.atlassian.net/"))[1]
    assert "[PR owner/repo#12](https://github.com/owner/repo/pull/12)" in sources
    assert "[Jira ABC-1](https://example.atlassian.net/browse/ABC-1)" in sources


def test_jira_watch_without_a_configured_base_url_is_plain_text() -> None:
    item = dict(ITEM, watch=[{"type": "jira", "key": "ABC-1"}])
    sources = _texts(cards.build_item_card(item, _options()))[1]
    assert sources == "Jira ABC-1"
    assert "http" not in sources


def test_a_linked_source_wins_over_watches_of_the_same_kind() -> None:
    item = dict(ITEM, links=["Lark 会话 https://example.com/chat/1"],
                watch=[{"type": "lark_chat", "chat": "oc_fake_chat_id", "label": "发布群"},
                        {"type": "lark_chat", "chat": "oc_other_chat_id", "label": "另一个群"}])
    sources = _texts(cards.build_item_card(item, _options()))[1]
    assert sources == "[Lark 会话](https://example.com/chat/1)"


def test_bare_url_link_gets_a_readable_label() -> None:
    item = dict(ITEM, links=["https://github.com/owner/repo/pull/12"])
    sources = _texts(cards.build_item_card(item, _options()))[1]
    assert sources.startswith("[PR owner/repo#12](")


def test_always_has_close_and_snooze_buttons() -> None:
    card = cards.build_item_card(ITEM, _options())
    action_block = next(e for e in card["elements"] if e["tag"] == "action")
    labels = [b["text"]["content"] for b in action_block["actions"]]
    assert cards.CLOSE_LABEL in labels
    assert cards.SNOOZE_LABEL in labels


def test_close_button_is_always_number_zero() -> None:
    """Whatever else the card offers, 0 closes. The number is on the button,
    not just in the footer, so tapping and typing are visibly one choice."""
    for n in (0, 1, 3, 5):
        action_block = next(e for e in cards.build_item_card(ITEM, _options(n))["elements"]
                            if e["tag"] == "action")
        close = next(b for b in action_block["actions"] if b["value"].get("dbox_action") == "close")
        assert close["text"]["content"] == "0 关闭此项"


def test_option_buttons_are_numbered_from_one() -> None:
    action_block = next(e for e in cards.build_item_card(ITEM, _options(3))["elements"]
                        if e["tag"] == "action")
    option_buttons = [b for b in action_block["actions"] if b["value"].get("dbox_action") == "option"]
    assert [b["text"]["content"] for b in option_buttons] == ["1 选项0", "2 选项1", "3 选项2"]


def test_option_title_keeps_its_full_24_column_budget_under_the_number() -> None:
    """The number is a prefix, not part of the title's allowance — a 24-column
    title must not lose two columns to it."""
    card = cards.build_item_card(ITEM, [{"title": "决" * 24, "actions": []}])
    action_block = next(e for e in card["elements"] if e["tag"] == "action")
    label = action_block["actions"][0]["text"]["content"]
    assert label == "1 " + "决" * 24


def test_footer_hint_names_the_numbers_the_card_answers_to() -> None:
    hints = {n: _texts(cards.build_item_card(ITEM, _options(n)))[-1] for n in (0, 1, 2, 3, 4)}
    assert "回 1–3 选择 · 回 0 关闭此项" in hints[3]
    assert "回 1–3 选择 · 回 0 关闭此项" in hints[4]  # only 3 are rendered
    assert "回 1–2 选择 · 回 0 关闭此项" in hints[2]
    # One option must not invite a "2" that would come back as "只有 1 个"
    assert "回 1 选择 · 回 0 关闭此项" in hints[1]
    assert "回 1" not in hints[0] and "回 0 关闭此项" in hints[0]


def test_closed_card_says_closed_rather_than_handled() -> None:
    card = cards.build_closed_card(ITEM)
    assert card["header"]["subtitle"]["content"] == "已关闭"
    body = card["elements"][0]["content"]
    assert "已关闭" in body and ITEM["title"] in body
    assert not [e for e in card["elements"] if e["tag"] == "action"]  # nothing left to press
    json.dumps(card, ensure_ascii=False)


def test_title_with_angle_bracket_and_ampersand_is_escaped_and_json_safe() -> None:
    item = dict(ITEM, title="a<b>c&d")
    card = cards.build_item_card(item, _options())
    raw = json.dumps(card, ensure_ascii=False)  # must not raise
    assert "<b>" not in raw
    assert "**a＜b＞c＆d**" in _texts(card)[0]


def test_four_options_render_only_three_plus_more_button() -> None:
    card = cards.build_item_card(ITEM, _options(4))
    action_block = next(e for e in card["elements"] if e["tag"] == "action")
    option_buttons = [b for b in action_block["actions"] if b["value"].get("dbox_action") == "option"]
    more_buttons = [b for b in action_block["actions"] if b["value"].get("dbox_action") == "more"]
    assert len(option_buttons) == 3
    assert len(more_buttons) == 1
    assert more_buttons[0]["text"]["content"] == "更多…"


def test_three_options_do_not_get_a_more_button() -> None:
    card = cards.build_item_card(ITEM, _options(3))
    action_block = next(e for e in card["elements"] if e["tag"] == "action")
    more_buttons = [b for b in action_block["actions"] if b["value"].get("dbox_action") == "more"]
    assert not more_buttons


def test_option_button_values_carry_item_and_index() -> None:
    card = cards.build_item_card(ITEM, _options(2))
    action_block = next(e for e in card["elements"] if e["tag"] == "action")
    option_buttons = [b for b in action_block["actions"] if b["value"].get("dbox_action") == "option"]
    assert option_buttons[0]["value"] == {"dbox_action": "option", "item": "D01", "index": 0}
    assert option_buttons[1]["value"] == {"dbox_action": "option", "item": "D01", "index": 1}


def test_handled_card_shows_label_and_results() -> None:
    card = cards.build_handled_card(ITEM, {"title": "关闭"}, ["状态改为 archived"])
    body = card["elements"][0]["content"]
    assert "关闭" in body
    assert "状态改为 archived" in body
    assert card["header"]["subtitle"]["content"] == "✓ 已处理"


def test_confirm_card_lists_actions_and_has_confirm_cancel_buttons() -> None:
    option = {"title": "回复确认", "actions": [{"type": "reply", "text": "收到"}]}
    card = cards.build_confirm_card(ITEM, option, "balanced policy confirms replies", pending_id=7)
    action_block = next(e for e in card["elements"] if e["tag"] == "action")
    labels = {b["text"]["content"]: b["value"] for b in action_block["actions"]}
    assert labels["确认"] == {"dbox_action": "confirm", "item": "D01", "pending": 7}
    assert labels["取消"] == {"dbox_action": "cancel", "item": "D01", "pending": 7}


def _groups(mine=(), running=(), waiting=()):
    return [(cards.GROUP_MINE, list(mine)), (cards.GROUP_RUNNING, list(running)),
            (cards.GROUP_WAITING, list(waiting))]


def test_list_card_counts_items_across_groups() -> None:
    card = cards.build_list_card(_groups(mine=[dict(ITEM, id="D01")], waiting=[dict(ITEM, id="D02")]))
    assert "2" in card["header"]["title"]["content"]


def test_list_card_labels_each_non_empty_group_and_skips_empty_ones() -> None:
    card = cards.build_list_card(_groups(mine=[dict(ITEM, id="D01")], running=[dict(ITEM, id="D02")]))
    texts = _texts(card)
    assert f"**{cards.GROUP_MINE} · 1**" in texts
    assert f"**{cards.GROUP_RUNNING} · 1**" in texts
    assert not any(cards.GROUP_WAITING in t for t in texts)


def test_list_card_rows_are_tappable_with_an_open_button() -> None:
    card = cards.build_list_card(_groups(mine=[dict(ITEM, id="D07")]))
    row = next(e for e in card["elements"] if e.get("tag") == "div")
    assert row["extra"]["value"] == {"dbox_action": "open", "item": "D07"}
    assert row["extra"]["text"]["content"] == "打开"


def test_list_card_caps_total_rows_and_says_how_many_are_left() -> None:
    many = [dict(ITEM, id=f"D{i:02d}") for i in range(10)]
    card = cards.build_list_card(_groups(mine=many, waiting=many), limit=5)
    assert len([e for e in card["elements"] if e.get("tag") == "div"]) == 5
    assert any("还有 15 项" in t for t in _texts(card))


def test_empty_list_card_says_so() -> None:
    card = cards.build_list_card(_groups())
    assert "没有轮到你的事项。" in _texts(card)


def test_search_card_uses_the_same_rows_with_a_status_marker() -> None:
    card = cards.build_search_card("发布", [dict(ITEM, id="D01", status="waiting")])
    row = next(e for e in card["elements"] if e.get("tag") == "div")
    assert "[等对方]" in row["text"]["content"]
    assert row["extra"]["value"]["dbox_action"] == "open"


def test_search_card_reports_no_hits() -> None:
    card = cards.build_search_card("找不到的词", [])
    assert "没搜到" in card["elements"][0]["content"]

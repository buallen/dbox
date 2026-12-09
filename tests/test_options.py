from dbox.agents import options
from dbox.tui.layout import display_width


def test_more_than_three_options_keeps_first_three_recommended() -> None:
    raw = [{"label": f"选项{i}"} for i in range(5)]
    out = options.normalize(raw)
    assert len(out) == 3
    assert out[0]["recommended"] is True
    assert all(not o["recommended"] for o in out[1:])


def test_long_title_is_clipped_to_24_columns_with_full_text_in_detail() -> None:
    full = "核对 12-02 阻断清零，发布后验证四张票并回复确认"  # well over 24 display columns
    out = options.normalize([{"label": full}])
    assert len(out[0]["title"]) <= len(full)
    assert display_width(out[0]["title"]) <= 24
    assert out[0]["title"].endswith("…")
    assert out[0]["detail"] == full


def test_short_title_is_not_truncated_and_has_no_detail() -> None:
    out = options.normalize([{"label": "关闭此项"}])
    assert out[0]["title"] == "关闭此项"
    assert out[0]["detail"] == ""


def test_zero_options_falls_back_to_manual_entry() -> None:
    out = options.normalize([])
    assert out == [{
        "title": "自己输入决策",
        "detail": "",
        "why": "",
        "confidence": 1.0,
        "recommended": True,
        "actions": [],
    }]


def test_none_input_falls_back_same_as_empty_list() -> None:
    assert options.normalize(None) == options.normalize([])


def test_entries_missing_a_label_are_dropped() -> None:
    out = options.normalize([{"why": "没有 label"}, {"label": "有效选项"}])
    assert len(out) == 1
    assert out[0]["title"] == "有效选项"


def test_why_and_actions_pass_through() -> None:
    raw = [{"label": "回复确认", "why": "信息已闭环", "actions": [{"type": "reply", "text": "ok"}]}]
    out = options.normalize(raw)
    assert out[0]["why"] == "信息已闭环"
    assert out[0]["actions"] == [{"type": "reply", "text": "ok"}]


def test_confidence_is_clamped_to_0_1_range() -> None:
    out = options.normalize([{"label": "a", "confidence": 5}, {"label": "b", "confidence": -2}])
    assert out[0]["confidence"] == 1.0
    assert out[1]["confidence"] == 0.0


def test_missing_confidence_defaults_to_1() -> None:
    out = options.normalize([{"label": "a"}])
    assert out[0]["confidence"] == 1.0


def test_non_dict_entries_are_ignored() -> None:
    out = options.normalize(["not a dict", {"label": "有效"}, 42])
    assert len(out) == 1
    assert out[0]["title"] == "有效"

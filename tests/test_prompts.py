from dbox.agents import prompts


def test_schema_caps_options_at_three() -> None:
    assert prompts.OPTIONS_SCHEMA["maxItems"] == 3 == prompts.MAX_OPTIONS


def test_system_prompt_mentions_title_width_and_max_options() -> None:
    assert str(prompts.MAX_OPTIONS) in prompts.SYSTEM
    assert str(prompts.TITLE_DISPLAY_COLUMNS) in prompts.SYSTEM


def test_system_prompt_has_no_hardcoded_identity() -> None:
    for name in ("Kan", "kan.lu", "StoreHub"):
        assert name not in prompts.SYSTEM


def test_build_prompt_includes_instruction_and_falls_back_when_empty() -> None:
    assert "决策选项" in prompts.build_prompt()
    assert "（暂无背景信息）" in prompts.build_prompt()
    out = prompts.build_prompt(summary="摘要", situation="现状")
    assert "摘要" in out and "现状" in out

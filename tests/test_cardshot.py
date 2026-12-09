"""`dbox lark preview <id> --png`: markdown decoding, layout that can't clip,
and the PNG itself.

The image is checked for *properties* rather than compared to a reference
bitmap — it is rasterized with whatever font this machine has, so a golden
file would only ever be a golden file for one machine.
"""
from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("PIL", reason="Pillow is only needed to rasterize card illustrations")

from dbox.engine import core as engine_core  # noqa: E402 - after the Pillow skip
from dbox.engine import larkd  # noqa: E402
from dbox.lark import cardshot  # noqa: E402

ITEM = {
    "id": "D12", "title": "核对发布清单", "kind": "回复", "priority": "P1", "status": "todo",
    "next": "跟产品确认范围", "due": "2026-12-05", "who": "Alice",
    "watch": [{"type": "gh_pr", "repo": "example/app", "number": 12}],
}


def _card() -> dict:
    """The card the engine pushes (schema 2.0, markdown inside column sets)."""
    return larkd.decision_card(engine_core, ITEM, {
        "summary": "对方已经回了，等你点头", "situation": "等你拍板",
        "options": [{"label": "照方案走", "why": "对方已经点头"}, {"label": "再问一轮", "why": "细节还没定"}]})


def test_runs_decodes_bold_grey_and_links() -> None:
    out = cardshot.runs("**说明** 后面 <font color='grey'>细节</font> 和 [PR example/app#12](https://x/y)")
    assert ("说明", "strong") in out
    assert ("细节", "dim") in out
    assert ("PR example/app#12", "link") in out
    assert not any("https://x/y" in text for text, _ in out)  # the url never shows as text


def test_runs_passes_plain_text_through_unchanged() -> None:
    assert cardshot.runs("来源：手动添加") == [("来源：手动添加", "body")]


def test_card_blocks_keep_the_header_and_every_button() -> None:
    blocks = cardshot.card_blocks(_card())
    kind, (title, subtitle, template) = blocks[0]
    assert kind == "header"
    assert title == "D12 · 核对发布清单" and "截止 2026-12-05" in subtitle
    assert template == larkd.PRI_TEMPLATE["P1"]
    text = ["".join(t for t, _ in runs) for k, runs in blocks if k == "text"]
    assert "1. 照方案走" in text and "2. 再问一轮" in text and "0. 关闭此项" in text


def test_wrap_breaks_long_cjk_text_into_several_lines() -> None:
    lines = cardshot._wrap([("一" * 40, "body")], 100, lambda text, style="body": 10.0 * len(text))
    assert len(lines) == 4
    assert "".join(text for line in lines for text, _ in line) == "一" * 40


def test_wrap_keeps_an_ascii_word_whole_when_it_can() -> None:
    lines = cardshot._wrap([("deploy after release", "body")], 80,
                           lambda text, style="body": 10.0 * len(text))
    assert [text for line in lines for text, _ in line] == ["deploy", "after", "release"]


def test_render_writes_a_png_tall_enough_for_every_block(tmp_path: Path) -> None:
    from PIL import Image

    out = cardshot.render(_card(), tmp_path / "card.png")
    assert out["path"].exists()
    img = Image.open(out["path"])
    assert img.width == 720
    # Header band + description + detail + sources + one button row, at the
    # 26px line height `render()` lays out with, cannot fit in less than this.
    assert img.height > 160
    assert out["size"] == (img.width, img.height)


def test_render_paints_the_kind_colour_in_the_header_band(tmp_path: Path) -> None:
    from PIL import Image

    out = cardshot.render(_card(), tmp_path / "card.png")
    colors = {rgb for _n, rgb in Image.open(out["path"]).convert("RGB").getcolors(maxcolors=1 << 20)}
    assert cardshot.TEMPLATE_RGB[larkd.PRI_TEMPLATE["P1"]] in colors


def test_render_draws_text_not_an_empty_card(tmp_path: Path) -> None:
    """A wrong font that draws nothing would still produce a valid PNG; the ink
    count is what catches that."""
    from PIL import Image

    out = cardshot.render(_card(), tmp_path / "card.png")
    img = Image.open(out["path"]).convert("RGB")
    # Glyphs are antialiased, so hardly any pixel is *exactly* `TEXT`: what has
    # to hold is that the body area below the header band is no longer plain
    # white. A font without the glyphs would leave it that way.
    body = img.crop((0, 85, img.width, img.height)).getcolors(maxcolors=1 << 20)
    ink = sum(n for n, rgb in body if max(rgb) < 200)
    assert ink > 500, f"only {ink} inked pixels under the header — the font drew (almost) nothing"


def test_render_creates_missing_parent_directories(tmp_path: Path) -> None:
    out = cardshot.render(_card(), tmp_path / "assets" / "deep" / "card.png")
    assert out["path"].exists()


def test_render_without_pillow_says_how_to_install_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_pillow():
        raise ImportError("No module named 'PIL'")

    monkeypatch.setattr(cardshot, "_pil_modules", no_pillow)
    with pytest.raises(RuntimeError, match="Pillow"):
        cardshot.render(_card(), tmp_path / "card.png")


def test_a_flat_card_with_buttons_renders_too(tmp_path: Path) -> None:
    card = {"header": {"title": {"content": "列表"}, "template": "blue"},
            "elements": [{"tag": "markdown", "content": "**轮到我** D12"},
                         {"tag": "action", "actions": [{"text": {"content": "打开"}, "type": "primary"}]}]}
    assert ("buttons", [("打开", "primary")]) in cardshot.card_blocks(card)
    assert cardshot.render(card, tmp_path / "list.png")["path"].exists()


def test_candidate_families_are_resolved_not_assumed_to_be_index_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression: `resolve_face()` read index 0 of every candidate file. In
    `Sarasa-SuperTTC.ttc` that is *Sarasa Gothic CL ExtraLight* (proportional,
    light) while the entry asks for `Sarasa Term SC` — so card illustrations
    came out in a different typeface and weight from the TUI screenshots next
    to them in the README. Both renderers must go through
    `fontset.scan_faces()`."""
    from dbox import fontset as fontset_mod

    monkeypatch.delenv(fontset_mod.SPEC_ENV, raising=False)
    monkeypatch.setattr(fontset_mod, "MONO_CJK_CANDIDATES",
                        ((__file__, ("Wanted Family",)),))
    monkeypatch.setattr(fontset_mod, "scan_faces", lambda path, families, limit=400: [(217, 218)])
    asked: list[int] = []

    def fake_load(path, index, size):
        asked.append(index)
        return f"face@{index}"

    monkeypatch.setattr(fontset_mod, "load_face", fake_load)
    monkeypatch.setattr(cardshot, "_has_ink", lambda face, ch: True)

    face, label = cardshot.resolve_face(None, 17)
    assert asked == [217], f"loaded index {asked}, not the one scan_faces named"
    assert face == "face@217"
    assert label.endswith("#217")


def test_card_and_screenshot_pick_the_same_face_of_the_same_file() -> None:
    """The whole point of `dbox/fontset.py`: one typeface across a README's
    screenshots and its card illustrations."""
    import importlib.util

    from dbox import fontset as fontset_mod

    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("dbox_shot_for_cardshot", root / "tools" / "shot.py")
    shot = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shot)

    fontset = shot.build_fontset(8)
    if fontset.spec is None:
        pytest.skip("this machine falls back to the multi-face combo; no single face to compare")
    _face, label = cardshot.resolve_face(None, 17)
    if label == "pillow-default":
        pytest.skip("no CJK font on this machine")
    # `fontset.spec` is "<path>#<index>", the card label "<filename>#<index>".
    path, _, index = fontset.spec.rpartition("#")
    assert label == f"{fontset_mod.expand(path).name}#{index}"


def test_env_var_pins_the_font(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Same setting `tools/shot.py` honours, so docs images share a typeface."""
    from dbox import fontset as fontset_mod

    face, label = cardshot.resolve_face(None, 17)
    if label == "pillow-default":
        pytest.skip("no CJK font on this machine to pin")
    monkeypatch.setenv(fontset_mod.SPEC_ENV, str(fontset_mod.MONO_CJK_CANDIDATES[0][0]))
    pinned_label = cardshot.resolve_face({"shot": {"font": "/nonexistent.ttf"}}, 17)[1]
    if fontset_mod.expand(fontset_mod.MONO_CJK_CANDIDATES[0][0]).exists():
        assert pinned_label.endswith("#0")
    else:  # env points at a file this machine doesn't have: fall through, don't crash
        assert pinned_label == label


def test_bold_inside_grey_font_drops_the_markers() -> None:
    assert cardshot.runs("<font color='grey'>在卡下**回复到话题**：1</font>") == [("在卡下回复到话题：1", "dim")]

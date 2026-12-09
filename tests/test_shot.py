"""Screenshot renderer: font selection and semantic colors.

Two regressions are pinned here. (1) `tools/shot.py` used to rasterize with a
*proportional* Unicode face, so glyphs wider than their column got painted over
by the next cell's background rect — D came out looking like C, M like N.
(2) `Theme` is a process-wide singleton, so a second render in one process used
to keep the first render's pair numbers and come out colorless.
"""
from __future__ import annotations

import curses
import importlib.util
import json
from datetime import datetime
from pathlib import Path

import pytest

from dbox import fontset as fontset_mod
from dbox.tui import app
from dbox.tui import theme

ROOT = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location("dbox_shot_tool", ROOT / "tools" / "shot.py")
shot = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(shot)

pytest.importorskip("PIL", reason="Pillow is only needed to rasterize screenshots")

CELL_W = 8
SEMANTIC = ("accent", "warning", "error", "success")

# `tools/shot.py` replaces these on the real curses module while it renders.
_PATCHED = (
    "color_pair", "pair_number", "init_pair", "init_color", "use_default_colors", "curs_set",
    "has_colors", "can_change_color", "update_lines_cols", "def_prog_mode", "reset_prog_mode",
    "endwin", "newwin", "COLORS", "COLOR_PAIRS",
)


@pytest.fixture(autouse=True)
def _isolate_curses_and_theme(monkeypatch):
    """Undo shot.py's global curses patching (and the THEME pairs registered
    against it) so these tests can't leak into the rest of the suite."""
    monkeypatch.delenv(fontset_mod.SPEC_ENV, raising=False)
    # COLORS/COLOR_PAIRS only exist after a real start_color(), so "absent"
    # has to be restorable too, not just "had some value".
    missing = object()
    saved = {name: getattr(curses, name, missing) for name in _PATCHED}
    try:
        yield
    finally:
        for name, value in saved.items():
            if value is missing:
                if hasattr(curses, name):
                    delattr(curses, name)
            else:
                setattr(curses, name, value)
        theme.THEME.reset()


@pytest.fixture
def demo_dir(tmp_path):
    """A throwaway data dir with shot.py's own anonymized demo items, so these
    assertions never depend on a real decision box."""
    _, conn = shot._build_demo_env(tmp_path)
    conn.close()
    return tmp_path


def _image_colors(img) -> set[tuple[int, int, int]]:
    colors = img.convert("RGB").getcolors(1 << 20)
    assert colors is not None, "screenshot has more distinct colors than expected"
    return {rgb for _count, rgb in colors}


def _semantic_rgbs(name: str) -> set[tuple[int, int, int]]:
    """The RGB a semantic color can land on: its ANSI slot, plus the bright
    twin a terminal (and `_grid_to_image`) uses when the cell is bold."""
    slot = getattr(curses, theme._PAIR_COLOR[name])
    return {shot._ANSI_16[slot], shot._ANSI_16[slot + 8]}


def _probed_fontset_or_skip():
    """The fontset `build_fontset` resolves on *this* machine, but only when it
    came from one pinnable file. A machine with no single CJK terminal font
    falls back to the latin+CJK combo (or Pillow's built-in), where neither
    cell-sized coverage nor a reproducible spec string is promised — so the
    font-selection assertions below skip there instead of failing. Keeping this
    portable matters: these tests run in a public repo, on machines that have
    none of the candidate fonts installed."""
    fontset = shot.build_fontset(CELL_W, {})
    if fontset.spec is None:
        pytest.skip(f"no single-file CJK terminal font here (using {fontset.label})")
    return fontset


# ---- font selection ----


def test_probe_picks_a_terminal_shaped_font():
    fontset = _probed_fontset_or_skip()
    for ch in shot._PROBE_ASCII + shot._PROBE_CJK:
        face = fontset.for_char(ch)
        assert face.getlength(ch) <= shot._char_width(ch) * CELL_W + 0.5, ch


def test_probe_keeps_box_drawing_and_marks_inside_their_column():
    fontset = _probed_fontset_or_skip()
    for ch in shot._PROBE_GLYPHS:
        assert fontset.for_char(ch).getlength(ch) <= shot._char_width(ch) * CELL_W + 0.5, ch


def test_proportional_font_is_rejected_by_the_probe():
    """The D->C / M->N artifact came from a proportional face passing as usable."""
    path = Path("/System/Library/Fonts/Supplemental/Arial Unicode.ttf")
    if not path.exists():
        pytest.skip("Arial Unicode not installed")
    probe = shot._PROBE_ASCII + shot._PROBE_GLYPHS + shot._PROBE_CJK
    # It can be shrunk until nothing overflows, but it can never be cell-sized,
    # which is the rule `_probe_fontset` actually selects on.
    assert shot._best_size(path, 0, CELL_W, probe, strict=True) is None


def test_env_var_pins_the_font(monkeypatch):
    fontset = _probed_fontset_or_skip()
    monkeypatch.setenv(fontset_mod.SPEC_ENV, fontset.spec)
    pinned = shot.build_fontset(CELL_W, {"shot": {"font": "/nonexistent/ignored.ttf"}})
    assert (pinned.label, pinned.spec) == (fontset.label, fontset.spec)  # env wins over config


def test_config_font_is_used_when_no_env_var():
    fontset = _probed_fontset_or_skip()
    configured = shot.build_fontset(CELL_W, {"shot": {"font": fontset.spec}})
    assert (configured.label, configured.spec) == (fontset.label, fontset.spec)


def test_combo_and_default_fontsets_report_no_pinnable_spec():
    """The flip side of `_probed_fontset_or_skip`: the fallbacks must actually
    say they are unpinnable, or the skip above silently stops skipping."""
    from PIL import ImageFont

    assert shot.FontSet([ImageFont.load_default(16)], CELL_W, 16, "pillow-default").spec is None
    combo = shot._combo_fontset(CELL_W)
    if combo is not None:
        assert combo.spec is None


def test_missing_font_spec_falls_back_to_probing(capsys):
    fallback = shot.build_fontset(CELL_W, {"shot": {"font": "/nonexistent/none.ttf"}})
    assert fallback.label == shot.build_fontset(CELL_W, {}).label
    assert "not found" in capsys.readouterr().err


def test_font_spec_parses_ttc_index():
    path, index = shot._parse_spec("~/fonts/Some.ttc#217")
    assert index == 217
    assert not str(path).startswith("~")
    assert shot._parse_spec("/a/b.ttf")[1] == 0


# ---- glyph coverage probing ----


def _stub_bitmap(tag: str, glyphs: str, ch: str) -> bytes:
    """A character outside `glyphs` rasterizes exactly like this face's
    .notdef, which is how `_draws` is supposed to recognize it as missing."""
    if ch == " ":
        return f"{tag}:blank".encode()
    return f"{tag}:{ch if ch in glyphs else 'notdef'}".encode()


class _StubFace:
    """Stand-in for a Pillow face whose glyph coverage is declared, not real."""

    def __init__(self, tag: str, glyphs: str) -> None:
        self.tag, self.glyphs = tag, glyphs

    def bitmap(self, ch: str) -> bytes:
        return _stub_bitmap(self.tag, self.glyphs, ch)


class _SlottedFace:
    """A face that refuses attribute assignment, so the memo can't be stored."""

    __slots__ = ("tag", "glyphs")

    def __init__(self, tag: str, glyphs: str) -> None:
        self.tag, self.glyphs = tag, glyphs

    def bitmap(self, ch: str) -> bytes:
        return _stub_bitmap(self.tag, self.glyphs, ch)


@pytest.fixture
def stub_bitmaps(monkeypatch):
    monkeypatch.setattr(shot, "_bitmap", lambda face, ch: face.bitmap(ch))


def test_draws_separates_real_glyphs_from_blank_and_notdef(stub_bitmaps):
    face = _StubFace("a", "决A")
    assert shot._draws(face, "决")
    assert shot._draws(face, "A")
    assert not shot._draws(face, "✗")       # rasterizes as this face's .notdef
    assert not shot._draws(face, " ")


def test_blank_probe_memo_is_owned_by_the_face(stub_bitmaps):
    """Pins the `id(face)` cache bug: `_best_size` builds and drops one face
    per candidate size, and CPython hands the freed address to the next one, so
    a module-level dict keyed on the address could answer for a face that no
    longer exists — making a missing glyph read as present. The memo therefore
    has to hang off the face, which is the only owner that cannot outlive it."""
    face = _StubFace("a", "A")
    assert shot._draws(face, "A")
    assert face._dbox_blank == shot._blank_bitmaps(face)
    assert not any(isinstance(default, dict) for default in shot._draws.__defaults__ or ())


def test_each_face_is_probed_against_its_own_blank(stub_bitmaps):
    """Two faces with different .notdef bitmaps must not share a probe."""
    rich, poor = _StubFace("rich", "决"), _StubFace("poor", "")
    assert shot._blank_bitmaps(rich) != shot._blank_bitmaps(poor)
    assert shot._draws(rich, "决")
    assert not shot._draws(poor, "决")


def test_missing_glyph_stays_missing_across_many_short_lived_faces(stub_bitmaps):
    """The real-world shape of the bug: a long run of faces created and dropped
    one after another, each asked about a glyph it does not have."""
    for i in range(300):
        face = _StubFace(f"f{i}", "A")
        assert shot._draws(face, "A")
        assert not shot._draws(face, "决"), f"face {i} reported a missing glyph as present"
        del face


def test_a_face_refusing_attributes_is_still_probed_correctly(stub_bitmaps):
    face = _SlottedFace("slotted", "A")
    assert shot._draws(face, "A")
    assert not shot._draws(face, "决")
    assert not hasattr(face, "_dbox_blank")


# ---- rendering ----


def test_main_screenshot_has_every_semantic_color(demo_dir, monkeypatch):
    monkeypatch.setenv("DBOX_THEME", "color")   # this checks the ANSI accent palette
    img, overflow, _ = shot.render_frame(120, 42, "main", demo_dir)
    assert img is not None
    assert overflow == []
    colors = _image_colors(img)
    for name in SEMANTIC:
        assert _semantic_rgbs(name) & colors, f"{name} 语义色没有出现在 120x42 main 截图里"


def test_colors_survive_a_second_render_in_the_same_process(demo_dir, monkeypatch):
    monkeypatch.setenv("DBOX_THEME", "color")   # this checks the ANSI accent palette
    """Without `Theme.reset()` the second render keeps the first render's now
    dangling pair numbers and comes out colorless."""
    shot.render_frame(120, 42, "main", demo_dir)
    img, _, _ = shot.render_frame(120, 42, "main", demo_dir)
    colors = _image_colors(img)
    for name in SEMANTIC:
        assert _semantic_rgbs(name) & colors, f"{name} 语义色在第二次渲染时丢失"


@pytest.mark.parametrize("size", [(70, 14), (84, 28), (100, 30), (120, 42), (160, 50)])
@pytest.mark.parametrize("mode", ["main", "decision", "report", "splash"])
def test_every_size_and_mode_renders_without_overflow(demo_dir, size, mode):
    _img, overflow, _ = shot.render_frame(size[0], size[1], mode, demo_dir)
    assert overflow == []


# ---- demo data (the README asset set) ----


def test_demo_gif_is_long_enough_to_show_the_animation():
    """The README's main view is an animated GIF, and one spinner cycle is 10
    frames: fewer than ~24 and it reads as a stuttering still, which is why
    tasks.md pins a floor here rather than leaving the count to taste."""
    assert shot.DEMO_GIF_FRAMES >= 24
    assert shot.DEMO_GIF_FRAMES % 10 == 0, "整数个 spinner 周期，GIF 循环才不跳帧"


def test_demo_config_is_built_from_defaults_not_the_renderer_s_own(monkeypatch):
    """These images get committed, and the header prints `user · host`, the
    Lark/模型池 state and Jira links straight out of config — so the demo must
    never read whoever-is-rendering-it's own config file."""
    monkeypatch.setattr(shot.config_mod, "load", lambda *a, **k: pytest.fail("demo read the user's config"))
    cfg = shot.demo_cfg()
    assert cfg["ui"]["identity"] == "demo · dbox"
    assert cfg["models"]["claude"]["order"] and cfg["lark"]["app_id"]
    assert cfg["lark"]["app_secret_cmd"] == ""  # no credential command of anyone's


def test_demo_items_carry_no_real_identifiers():
    """Mirrors tools/scan_private.py's rules on the one file that invents data:
    placeholder people, example repos, no Lark ids, no absolute home paths."""
    blob = json.dumps(shot._demo_items(datetime(2026, 12, 2, 9, 0, tzinfo=shot._TZ8)), ensure_ascii=False)
    for pattern in ("oc_", "ou_", "cli_a", "/Users/"):
        assert pattern not in blob, pattern
    assert "example/app" in blob  # repos are the reserved example.com-style name


def test_demo_env_seeds_everything_the_dashboard_reads(tmp_path):
    """The old demo data left the header at `0 动作 · 0 决策`, `模型池 未配置`
    and a 0% progress bar, so the README showed an empty box. Each of these
    four is one of those blanks."""
    store, conn = shot._build_demo_env(tmp_path)
    try:
        statuses = {row["item_id"]: row["status"] for row in
                    conn.execute("SELECT item_id, status FROM runs ORDER BY id").fetchall()}
        assert statuses["D01"] == shot.db_mod.RUN_RUNNING          # 执行中 spinner
        assert statuses["D05"] == shot.db_mod.RUN_DONE             # ● 新报告
        assert statuses["D07"] == shot.db_mod.RUN_FAILED           # ✗ 执行失败
        assert conn.execute("SELECT COUNT(*) FROM interaction_events").fetchone()[0] == sum(shot._DEMO_ACTIVITY)
        assert len(shot.db_mod.latest_generation(conn, "D01")["options"]) == 3
        running_id = conn.execute(
            "SELECT id FROM runs WHERE item_id='D01' AND status=? ", (shot.db_mod.RUN_RUNNING,)
        ).fetchone()[0]
        assert (tmp_path / "runs" / f"{running_id}.jsonl").exists()  # 详情面板的步骤列表
        assert store.load()["items"]
    finally:
        conn.close()


def test_demo_run_in_flight_is_the_one_with_a_finished_run_behind_it(tmp_path):
    """The header reports on the *newest* run in flight, and estimates its
    progress from past runs of the same item — so the newest one has to be the
    item that has a finished run, or the README shows a 0% bar."""
    _store, conn = shot._build_demo_env(tmp_path)
    try:
        newest = app.active_run(conn)
        assert newest is not None and newest.item_id == "D01"
        ratio, elapsed = app.run_progress(conn, newest, datetime.now(shot._TZ8))
        assert 0.3 < ratio < 0.98 and elapsed
    finally:
        conn.close()


def test_default_theme_is_black_white_grey_only(demo_dir, monkeypatch):
    """12-02「还是黑白灰吧」：默认主题不出现任何彩色，只有终端底色、字色和灰。"""
    monkeypatch.delenv("DBOX_THEME", raising=False)
    img, overflow, _ = shot.render_frame(120, 42, "main", demo_dir)
    assert overflow == []
    colors = _image_colors(img)
    saturated = {c for c in colors if max(c) - min(c) > 16}
    assert not saturated, f"默认主题里出现了彩色：{sorted(saturated)[:5]}"

import importlib

import pytest

from dbox.tui import theme


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for var in ("DBOX_ASCII", "TERM", "NO_COLOR"):
        monkeypatch.delenv(var, raising=False)


def test_ascii_mode_off_by_default():
    assert theme.ascii_mode() is False
    assert theme.glyph("unread") == "●"
    assert theme.spinner_frames() == theme.SPINNER_FRAMES


def test_dbox_ascii_env_forces_ascii_glyphs(monkeypatch):
    monkeypatch.setenv("DBOX_ASCII", "1")
    assert theme.ascii_mode() is True
    assert theme.glyph("unread") == "*"
    assert theme.glyph("cursor") == ">"
    assert theme.spinner_frames() == theme.SPINNER_FRAMES_ASCII


def test_term_dumb_forces_ascii_glyphs(monkeypatch):
    monkeypatch.setenv("TERM", "dumb")
    assert theme.ascii_mode() is True
    assert theme.glyphs() == dict(theme.GLYPHS_ASCII)


def test_glyphs_returns_full_unicode_table_by_default():
    g = theme.glyphs()
    assert set(g) == set(theme.GLYPHS_ASCII)
    assert g["corner_tl"] == "╭"


def test_no_color_env_detected():
    assert theme.no_color() is False
    import os

    os.environ["NO_COLOR"] = "1"
    try:
        assert theme.no_color() is True
    finally:
        del os.environ["NO_COLOR"]


def test_theme_attr_without_setup_has_no_color_pair():
    t = theme.Theme()
    # setup() never called (no live curses screen in this test) -> no pairs registered.
    attr = t.attr("accent", bold=True)
    assert attr & 0xFF00 == 0  # no color_pair bits set
    assert attr != 0  # bold bit still applied


def test_theme_attr_muted_implies_dim():
    import curses

    t = theme.Theme()
    assert t.attr("muted") & curses.A_DIM


def test_module_reimport_is_stable():
    # sanity: re-importing doesn't blow up or mutate shared tables unexpectedly.
    importlib.reload(theme)
    assert theme.glyph("failed") == "✗"

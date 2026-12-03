"""The TUI leaves the mouse to the terminal by default so on-screen text can be
selected and copied; `ui.mouse = "wheel"` opts back into grabbing the wheel."""
from __future__ import annotations

import curses

import pytest

from dbox.tui import app as app_mod


@pytest.mark.parametrize("cfg, expected", [
    (None, False),
    ({}, False),
    ({"ui": {}}, False),
    ({"ui": {"mouse": "select"}}, False),
    ({"ui": {"mouse": "wheel"}}, True),
    ({"ui": {"mouse": True}}, True),
])
def test_mouse_capture_is_opt_in(cfg, expected) -> None:
    assert app_mod.mouse_capture(cfg) is expected


class _Screen:
    def keypad(self, _flag) -> None: ...
    def timeout(self, _ms) -> None: ...


@pytest.mark.parametrize("cfg, grabs", [({}, False), ({"ui": {"mouse": "wheel"}}, True)])
def test_run_only_grabs_the_mouse_when_asked(monkeypatch, cfg, grabs) -> None:
    masks, writes = [], []
    monkeypatch.setattr(curses, "curs_set", lambda *_: None)
    monkeypatch.setattr(curses, "mousemask", lambda m: masks.append(m) or (m, 0))
    monkeypatch.setattr(curses, "mouseinterval", lambda *_: None)
    monkeypatch.setattr(app_mod, "_term_write", writes.append)
    monkeypatch.setattr(app_mod, "App", lambda *a, **k: object())
    monkeypatch.setattr(app_mod, "_run_loop", lambda *a, **k: None)

    app_mod.run(_Screen(), store=None, conn=None, cfg=cfg)

    assert bool(masks) is grabs
    assert (app_mod._SGR_MOUSE_ON in writes) is grabs
    assert (app_mod._SGR_MOUSE_OFF in writes) is grabs

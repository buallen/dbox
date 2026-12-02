import pytest

from dbox import db as db_mod
from dbox.store import Store
from dbox.tui import anim, theme
from dbox.tui import app as app_mod


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for var in ("DBOX_NO_ANIM", "DBOX_ASCII", "TERM"):
        monkeypatch.delenv(var, raising=False)


def test_frame_zero_without_no_anim_at_t0():
    assert anim.frame(150, now=0.0) == 0


def test_frame_advances_with_now():
    assert anim.frame(150, now=0.3) == 2  # 300ms / 150ms period
    assert anim.frame(150, now=1.0) == 6


def test_no_anim_env_pins_frame_to_zero(monkeypatch):
    monkeypatch.setenv("DBOX_NO_ANIM", "1")
    assert anim.frame(150, now=0.0) == 0
    assert anim.frame(150, now=5.0) == 0
    assert anim.frame() == 0


def test_spinner_cycles_through_frames():
    frames = theme.SPINNER_FRAMES
    assert anim.spinner(now=0.0) == frames[0]
    assert anim.spinner(now=0.15) == frames[1]
    assert anim.spinner(now=0.30) == frames[2]


def test_no_anim_spinner_is_static_arrow(monkeypatch):
    monkeypatch.setenv("DBOX_NO_ANIM", "1")
    assert anim.spinner(now=0.0) == "▶"
    assert anim.spinner(now=99.0) == "▶"


def test_no_anim_spinner_ascii_fallback(monkeypatch):
    monkeypatch.setenv("DBOX_NO_ANIM", "1")
    monkeypatch.setenv("DBOX_ASCII", "1")
    assert anim.spinner(now=0.0) == ">"


def test_active_reflects_no_anim(monkeypatch):
    assert anim.active() is True
    monkeypatch.setenv("DBOX_NO_ANIM", "1")
    assert anim.active() is False


def test_pulse_toggles_every_450ms():
    assert anim.pulse(now=0.0) is True
    assert anim.pulse(now=0.45) is False
    assert anim.pulse(now=0.90) is True


def test_no_anim_pulse_always_bold(monkeypatch):
    monkeypatch.setenv("DBOX_NO_ANIM", "1")
    assert anim.pulse(now=0.0) is True
    assert anim.pulse(now=0.45) is True


def test_bar_renders_filled_and_empty_cells():
    assert anim.bar(0.0, 10) == theme.glyph("bar_empty") * 10
    assert anim.bar(1.0, 10) == theme.glyph("bar_full") * 10
    assert anim.bar(0.6, 10) == theme.glyph("bar_full") * 6 + theme.glyph("bar_empty") * 4


def test_bar_clamps_out_of_range_ratio():
    assert anim.bar(-1, 4) == theme.glyph("bar_empty") * 4
    assert anim.bar(2, 4) == theme.glyph("bar_full") * 4


def test_ticker_offset_static_when_text_fits():
    assert anim.ticker_offset(text_width=10, window=20, now=1.0) == 0


def test_ticker_offset_static_under_no_anim(monkeypatch):
    monkeypatch.setenv("DBOX_NO_ANIM", "1")
    assert anim.ticker_offset(text_width=100, window=20, now=5.0) == 0


def test_ticker_offset_bounces_between_0_and_span():
    span = 100 - 20
    offsets = {anim.ticker_offset(text_width=100, window=20, now=t) for t in (0.0, 3.0, 6.0, 9.0, 12.0)}
    assert all(0 <= o <= span for o in offsets)


# ---- main loop: does the idle screen get redrawn? (spec AC#3) ----


class LoopScreen:
    """Screen stand-in that records the `getch()` timeout the main loop asks
    for and replays a fixed key queue (-1 = the timeout fired, no key)."""

    def __init__(self, *keys: int) -> None:
        self.timeouts: list[int] = []
        self.queue = list(keys)

    def getmaxyx(self):
        return (42, 120)

    def keypad(self, flag):
        pass

    def timeout(self, ms):
        self.timeouts.append(ms)

    def erase(self):
        pass

    def refresh(self):
        pass

    def getch(self):
        return self.queue.pop(0) if self.queue else ord("q")


def _drive(monkeypatch, tmp_path, *keys: int) -> tuple[LoopScreen, list[int]]:
    """Run the real main loop against a fake screen; returns it plus one entry
    per frame that was actually drawn."""
    store = Store(tmp_path)
    store.save({"version": 1, "last_refresh": None,
                "items": [{"id": "D01", "title": "示例事项", "status": "todo",
                           "watch": [], "watch_state": {}}]})
    conn = db_mod.connect(tmp_path)
    frames: list[int] = []
    monkeypatch.setenv("NO_COLOR", "1")  # no initscr() here, so skip color setup
    monkeypatch.setattr(app_mod.curses, "curs_set", lambda n: None)
    monkeypatch.setattr(app_mod.curses, "doupdate", lambda: None)
    monkeypatch.setattr(app_mod.App, "draw", lambda self, scr, **kw: frames.append(1))
    scr = LoopScreen(*keys)
    try:
        app_mod.run(scr, store, conn)
    finally:
        conn.close()
    return scr, frames


def test_no_anim_main_loop_blocks_and_draws_once_per_key(monkeypatch, tmp_path):
    monkeypatch.setenv("DBOX_NO_ANIM", "1")
    assert app_mod.loop_timeout() == -1
    # Static loop: it still wakes every IDLE_POLL_MS to notice data another
    # process wrote, but two keys (one move, one quit) cost exactly two frames
    # and an idle wake-up with nothing changed costs none.
    scr, frames = _drive(monkeypatch, tmp_path, ord("j"), -1, -1, ord("q"))
    assert scr.timeouts == [app_mod.IDLE_POLL_MS]
    assert len(frames) == 2


def test_animated_main_loop_redraws_on_every_tick(monkeypatch, tmp_path):
    assert app_mod.loop_timeout() == anim.PERIOD_MS == 150
    # Here -1 means "the 150ms timeout fired": each one is a real animation frame.
    scr, frames = _drive(monkeypatch, tmp_path, -1, -1, ord("q"))
    assert scr.timeouts == [150]
    assert len(frames) == 3

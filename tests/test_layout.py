import re
import sqlite3
from datetime import datetime

from dbox import db as db_mod
from dbox.models import Item
from dbox.store import Store
from dbox.tui import app as app_mod
from dbox.tui import layout, theme, widgets


class FakeWin:
    """Minimal curses-window stand-in: records what landed in which cell so a
    test can assert on both the text and the per-column attribute, without a
    real screen."""

    def __init__(self, height: int, width: int) -> None:
        self.h, self.w = height, width
        self.cells = [[(" ", 0) for _ in range(width)] for _ in range(height)]

    def getmaxyx(self):
        return (self.h, self.w)

    def erase(self):
        self.cells = [[(" ", 0) for _ in range(self.w)] for _ in range(self.h)]

    def noutrefresh(self):
        self.flushed = True

    def addstr(self, y, x, s, attr=0):
        for ch in s:
            step = layout.display_width(ch)
            if 0 <= y < self.h and 0 <= x < self.w:
                self.cells[y][x] = (ch, attr)
                if step == 2 and x + 1 < self.w:
                    self.cells[y][x + 1] = ("", attr)
            x += step

    def _flat(self, y: int) -> list[tuple[str, int]]:
        # A wide character owns two cells but contributes one character, so
        # indexing into `text()` only lines up with the attributes once the
        # continuation cells are dropped.
        return [(ch, attr) for ch, attr in self.cells[y] if ch != ""]

    def text(self, y: int) -> str:
        return "".join(ch for ch, _ in self._flat(y))

    def attr_of(self, y: int, needle: str) -> int:
        flat = self._flat(y)
        return flat["".join(ch for ch, _ in flat).index(needle)][1]


def test_width_70_height_14_is_too_small():
    lo = layout.compute(70, 14)
    assert lo.too_small is True
    for rect in lo.panels():
        assert rect.empty


def test_width_84_height_28_is_single_column_with_folded_header():
    lo = layout.compute(84, 28)
    assert lo.too_small is False
    assert lo.dual_column is False
    assert lo.right.empty  # no detail panel
    assert lo.header.h == 1  # header folds to 1 line (H < 30)
    assert lo.left.w == 84


def test_width_120_height_42_has_full_header_and_split_panels():
    lo = layout.compute(120, 42)
    assert lo.too_small is False
    assert lo.header.h == 6
    assert lo.dual_column is True
    assert lo.left.w == 50
    assert lo.right.w == 70
    assert lo.left.w + lo.right.w == 120


def test_width_200_height_60_caps_list_panel_at_45_percent():
    lo = layout.compute(200, 60)
    assert lo.dual_column is True
    assert lo.left.w == 90
    assert lo.right.w == 200 - 90


def test_width_300_caps_list_panel_at_96():
    lo = layout.compute(300, 80)
    assert lo.left.w == 96


def test_panels_never_overlap_across_a_size_matrix():
    sizes = [(70, 14), (71, 15), (84, 28), (92, 29), (100, 30), (120, 42), (160, 50), (200, 60), (300, 80)]
    for w, h in sizes:
        lo = layout.compute(w, h)
        panels = [p for p in lo.panels() if not p.empty]
        for i, a in enumerate(panels):
            for b in panels[i + 1 :]:
                assert not a.overlaps(b), f"{w}x{h}: {a} overlaps {b}"


def test_height_below_20_drops_ticker_row():
    lo = layout.compute(100, 19)
    assert lo.show_ticker is False
    assert lo.ticker.empty
    lo2 = layout.compute(100, 20)
    assert lo2.show_ticker is True
    assert not lo2.ticker.empty


def test_all_panels_fit_within_declared_size():
    for w, h in [(71, 15), (84, 28), (120, 42), (160, 50), (200, 60)]:
        lo = layout.compute(w, h)
        for rect in lo.panels():
            if rect.empty:
                continue
            assert rect.x >= 0 and rect.y >= 0
            assert rect.x + rect.w <= w
            assert rect.y + rect.h <= h


def test_display_width_counts_cjk_as_two_columns():
    assert layout.display_width("abc") == 3
    assert layout.display_width("核对") == 4
    assert layout.display_width("a核b") == 4


def test_truncate_does_not_split_a_wide_character():
    title = "核对 12-02 阻断清零，发布后验证四张票"
    out = layout.truncate(title, 20)
    assert out == "核对 12-02 阻断清零…"
    assert layout.display_width(out) <= 20


def test_truncate_no_op_when_already_short_enough():
    assert layout.truncate("abc", 10) == "abc"
    assert layout.truncate("核对", 4) == "核对"


def test_pad_fills_to_exact_display_width():
    out = layout.pad("ab", 5)
    assert layout.display_width(out) == 5
    assert out == "ab   "


def test_pad_truncates_when_longer_than_width():
    out = layout.pad("核对清零", 5)
    assert layout.display_width(out) == 5


def test_keybar_segments_concatenate_back_to_the_plain_key_bar():
    from dbox.tui import keys

    for width in (20, 48, 999):
        for context in ("list", "decision", "report"):
            segments = keys.keybar_segments(context, width)
            assert "".join(text for text, _ in segments) == keys.keybar(context, width)


def test_keybar_segments_mark_the_key_itself():
    from dbox.tui import keys

    segments = keys.keybar_segments("list", 999)
    assert segments[0] == ("↵", True)
    assert ("决策", False) in segments
    assert all(not is_key for text, is_key in segments if text.strip() == "")


# ---- list row: tag column + relative-time column ----


def test_tag_column_is_right_aligned_before_the_age_column():
    win = FakeWin(1, 40)
    widgets.list_row(win, 0, 0, 40, "P1 D01 标题", tag="● 新报告", age="7m",
                     tag_width=12, age_width=3)
    line = win.text(0)
    assert line.startswith("P1 D01 标题")
    assert line.endswith(" 7m")           # age right-aligned in its own 3 columns
    assert re.search(r"新报告\s+7m$", line)  # at least one blank column between the two
    assert layout.display_width(line) == 40


def test_tag_column_carries_its_own_attribute():
    win = FakeWin(1, 40)
    widgets.list_row(win, 0, 0, 40, "P1 D01 标题", tag="✗ 执行失败", age="2h",
                     attr=0, tag_attr=0x1234, age_attr=0x5678, tag_width=12, age_width=3)
    assert win.attr_of(0, "✗") == 0x1234
    assert win.attr_of(0, "2h") == 0x5678
    assert win.attr_of(0, "P1") == 0       # the title keeps the row attribute


def test_tag_column_truncates_instead_of_pushing_the_age_out():
    win = FakeWin(1, 30)
    widgets.list_row(win, 0, 0, 30, "标题", tag="★ 一个非常长的标签文字", age="10d",
                     tag_width=12, age_width=3)
    line = win.text(0)
    assert line.endswith("10d")
    assert layout.display_width(line) == 30


def test_sparkline_scales_each_column_against_the_series_maximum():
    levels = theme.SPARK_LEVELS
    assert widgets.sparkline([0, 0, 0]) == levels[0] * 3
    bars = widgets.sparkline([0, 5, 10])
    assert len(bars) == 3
    assert bars[0] == levels[0] and bars[-1] == levels[-1]
    assert levels.index(bars[1]) > 0


def test_pool_dots_show_availability_out_of_total():
    on, off = theme.glyph("pool_on"), theme.glyph("pool_off")
    assert widgets.dots(3, 3) == on * 3
    assert widgets.dots(2, 3) == on * 2 + off
    assert widgets.dots(0, 0) == ""


# ---- dashboard header ----


def _stats(**over) -> app_mod.HeaderStats:
    base = dict(
        counts={"todo": 24, "running": 4, "waiting": 27, "snoozed": 11},
        total=66, pending=3, new_report=18, running=4, failed=2,
        spark="▁▂▃▅▇▅▃▂▁▁", actions_today=38, decisions_today=12,
        pools=(("Claude", 3, 3), ("GPT", 2, 3)), notify_ok=True, watch_points=77,
        last_refresh="21:42", countdown=35, clock="12-01 21:43", identity="demo · dbox",
    )
    base.update(over)
    return app_mod.HeaderStats(**base)


def test_header_lines_fill_all_six_dashboard_rows():
    lines = app_mod.header_lines(_stats(), now=0.0)
    assert len(lines) == 6
    assert all(left and right for left, right in lines[:5])


def test_header_counts_row_and_pills_match_the_stats():
    (counts_left, counts_right), _, _, _, _, (version, identity) = app_mod.header_lines(_stats(), now=0.0)
    assert "轮到我 24" in counts_left and "等对方 27" in counts_left and "暂缓 11" in counts_left
    assert counts_right.endswith("3 待确认")
    assert identity == "demo · dbox"
    assert version.startswith("v")


def test_header_activity_row_shows_the_spark_bar_and_today_totals():
    activity = app_mod.header_lines(_stats(), now=0.0)[1][0]
    assert "▁▂▃▅▇▅▃▂▁▁" in activity
    assert "38 动作" in activity and "12 决策" in activity


def test_header_agent_row_shows_the_running_run_progress_and_stopwatch():
    run = app_mod.Run(452, "D226", "running", False, None, None, started_at="2026-12-01 21:41")
    line = app_mod.header_lines(_stats(run=run, run_ratio=0.6, run_elapsed="2m14s"), now=0.0)[2][0]
    assert "run 452" in line and "60%" in line and "2m14s" in line
    assert theme.GLYPHS["bar_full"] in line and theme.GLYPHS["bar_empty"] in line


def test_header_pool_and_channel_rows_report_availability_and_countdown():
    pools = app_mod.header_lines(_stats(), now=0.0)[3][0]
    channel = app_mod.header_lines(_stats(), now=0.0)[4][0]
    assert "Claude" in pools and "3/3" in pools and "GPT" in pools and "2/3" in pools
    assert "77 跟踪点" in channel and "刷新 21:42" in channel and "35s" in channel


def test_header_pool_row_says_unconfigured_for_an_empty_pool():
    line = app_mod.header_lines(_stats(pools=(("Claude", 0, 0),)), now=0.0)[3][0]
    assert "Claude 未配置" in line


def test_header_folds_to_one_line_below_30_rows():
    win = FakeWin(1, 100)
    app_mod.draw_header(win, _stats(), now=0.0)
    line = win.text(0)
    assert line.startswith("◆ DBOX")
    assert "轮到我 24" in line and "12-01 21:43" in line
    assert layout.display_width(line) <= 100


def test_header_identity_falls_back_to_user_and_host():
    assert app_mod.identity_label({"ui": {"identity": "ci · runner"}}) == "ci · runner"
    assert app_mod.identity_label({"ui": {"identity": "-"}}) == ""
    assert " · " in app_mod.identity_label({})


# ---- the once-a-second part of the header (design-v5.md 动画清单) ----


def _at(hour: int, minute: int, second: int = 0) -> datetime:
    return datetime(2026, 12, 1, hour, minute, second, tzinfo=app_mod._TZ)


def test_header_stats_at_advances_clock_countdown_and_run_stopwatch():
    base = _stats(
        run=app_mod.Run(452, "D226", "running", False, None, None, started_at="2026-12-01 21:41"),
        run_started=_at(21, 41), run_median=600.0,
        refreshed_at=_at(21, 42), refresh_interval=300.0,
    )
    first, later = base.at(_at(21, 43)), base.at(_at(21, 44, 30))
    assert (first.clock, later.clock) == ("12-01 21:43", "12-01 21:44")
    assert (first.countdown, later.countdown) == (240, 150)
    assert (first.run_elapsed, later.run_elapsed) == ("2m00s", "3m30s")
    assert later.run_ratio > first.run_ratio > 0
    # Everything that came from a query is carried over untouched.
    assert (later.counts, later.spark, later.pools) == (base.counts, base.spark, base.pools)


def test_header_stats_at_drops_stale_countdown_and_stopwatch():
    overdue = _stats(refreshed_at=_at(21, 42), refresh_interval=60.0).at(_at(21, 59))
    assert overdue.countdown == 0
    # No refresh recorded and no run in flight: the fields stop being shown
    # rather than keeping whatever the previous snapshot held.
    idle = _stats().at(_at(21, 43))
    assert (idle.countdown, idle.run_elapsed, idle.run_ratio) == (0, "", 0.0)


def test_app_header_reticks_every_frame_without_a_reload(tmp_path, monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    store = Store(tmp_path)
    store.save({"version": 1, "last_refresh": "2026-12-02 08:55",
                "items": [{"id": "D01", "title": "示例事项", "status": "todo",
                           "watch": [], "watch_state": {}}]})
    conn = db_mod.connect(tmp_path)
    conn.execute("INSERT INTO runs (item_id, instruction, status, started_at) VALUES (?,?,?,?)",
                 ("D01", "跑一下", "running", "2026-12-02 08:50:00"))
    conn.commit()

    app = app_mod.App(store, conn, {"ui": {"identity": "demo · dbox", "refresh_interval": 600}})
    seen: list[app_mod.HeaderStats] = []
    monkeypatch.setattr(app_mod, "draw_header", lambda win, stats, now=None: seen.append(stats))
    monkeypatch.setattr(app_mod.curses, "newwin", lambda h, w, y, x: FakeWin(max(h, 1), max(w, 1)))

    scr = FakeWin(42, 120)
    for minute in (0, 1):
        app.draw(scr, now=0.0, clock_now=datetime(2026, 12, 2, 9, minute, tzinfo=app_mod._TZ))
    conn.close()

    assert [s.clock for s in seen] == ["12-02 09:00", "12-02 09:01"]
    assert [s.countdown for s in seen] == [300, 240]
    assert [s.run_elapsed for s in seen] == ["10m00s", "11m00s"]


def test_app_draw_flushes_every_panel_window(tmp_path, monkeypatch):
    """回归：12-02 主界面白屏——各面板画在独立 newwin 上，但只刷新了被 erase 的
    stdscr，子窗口从未提交到屏幕。draw() 必须先刷父窗口、再对每个面板 noutrefresh。"""
    monkeypatch.setenv("NO_COLOR", "1")
    store = Store(tmp_path)
    store.save({"version": 1, "last_refresh": None,
                "items": [{"id": "D01", "title": "示例事项", "status": "todo",
                           "watch": [], "watch_state": {}}]})
    conn = db_mod.connect(tmp_path)
    order: list[str] = []
    made: list[FakeWin] = []

    class Rec(FakeWin):
        def __init__(self, h, w, name):
            super().__init__(h, w)
            self.name = name

        def noutrefresh(self):
            order.append(self.name)

    def newwin(h, w, y, x):
        win = Rec(max(h, 1), max(w, 1), f"panel{len(made)}")
        made.append(win)
        return win

    monkeypatch.setattr(app_mod.curses, "newwin", newwin)
    app = app_mod.App(store, conn, {})
    app.draw(Rec(42, 120, "stdscr"), now=0.0)
    conn.close()

    assert made, "draw() 应该为各面板创建窗口"
    assert order[0] == "stdscr"
    assert sorted(order[1:]) == sorted(w.name for w in made)


# ---- activity ticker ----


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db_mod.init_schema(conn)
    return conn


def _row(item_id: str, **over) -> app_mod.RowVM:
    raw = {"id": item_id, "title": f"{item_id} 标题", "status": "todo", "watch": [], "watch_state": {}}
    raw.update(over)
    item = Item.from_dict(raw)
    return app_mod.RowVM(item=item, tag="", tag_label="", age="1h", source="手动添加")


def test_ticker_lists_finished_runs_newest_first():
    conn = _conn()
    for run_id, item_id, status in ((1, "D01", "done"), (2, "D02", "failed")):
        conn.execute("INSERT INTO runs (id, item_id, instruction, status, finished_at) VALUES (?,?,?,?,?)",
                     (run_id, item_id, "跑一下", status, "2026-12-02 09:00"))
    text = app_mod.build_ticker([], conn, app_mod.HeaderStats())
    assert text.index("run 2 执行失败 → D02") < text.index("run 1 完成 → D01")


def test_ticker_mentions_the_newest_inbound_message_and_the_refresh():
    conn = _conn()
    rows = [_row("D01", watch_state={"w": {"recent": [
        {"time": "2026-12-02 09:30", "who": "同事A", "text": "回复了"}]}})]
    stats = app_mod.HeaderStats(watch_points=77, last_refresh="09:31")
    text = app_mod.build_ticker(rows, conn, stats)
    assert "同事A 回复了 D01" in text
    assert "刷新 77 个跟踪点 · 09:31" in text


def test_ticker_is_empty_when_nothing_has_happened():
    assert app_mod.build_ticker([], _conn(), app_mod.HeaderStats()) == ""


def test_ticker_row_scrolls_without_splitting_a_wide_character():
    full = "⠹ 动态  " + "核对清零阻断发布" * 6
    width = 30
    for offset in range(0, layout.display_width(full) - width):
        chunk = layout.slice_columns(full, offset, width)
        assert layout.display_width(chunk) == width


def test_ticker_row_draws_nothing_when_there_is_no_activity():
    win = FakeWin(1, 40)
    app_mod.draw_ticker(win, "", now=0.0)
    assert win.text(0).strip() == ""

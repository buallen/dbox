"""`dbox tui` driven as a real process on a real pty.

Why this file has to exist: on 2026-12-02 every region of the main screen was a
`curses.newwin` child window while the main loop only called
`stdscr.refresh()`, so the real `dbox tui` painted a blank screen — and all 479
unit tests stayed green, because they call the `draw*()` functions against a
fake window object and never go through a terminal. No amount of draw-function
unit testing can catch that class of bug; only spawning the actual entry point
against a terminal can.

So: open a pty of a given size, start `python -m dbox --data <fixture> tui`,
wait for the splash to finish, mark that spot in the output stream, type the
documented keys, and assert the bytes that arrive *after the splash* contain the
main screen (「轮到我」 plus at least five item ids). `test_regression_guard`
below records how this was proved to fail against the broken version.
"""
from __future__ import annotations

import fcntl
import json
import os
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

# Escape sequences have to come out before any text assertion: curses writes
# cursor moves and SGR attributes between the strings we are looking for.
_ANSI = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]"          # CSI ... final byte
    r"|\][^\x07\x1b]*(?:\x07|\x1b\\)"       # OSC ... BEL / ST
    r"|[()][0-9A-Za-z]"                     # charset selection
    r"|[0-9A-Za-z=><])"                     # single-char escapes
)
ITEM_ID_RE = re.compile(r"D\d{2,3}")

# 70x14 is `layout.MIN_WIDTH` x `MIN_HEIGHT`, and `layout.compute()` calls that
# size itself too small on purpose, so there the main screen is 「窗口太小」
# rather than a dashboard. Below 15 rows the splash also degrades to its
# one-line compact form, which has no 「按任意键进入」 prompt.
SIZES = (
    pytest.param(120, 42, "按任意键进入", True, id="120x42"),
    pytest.param(84, 28, "按任意键进入", True, id="84x28"),
    pytest.param(70, 14, "启动中", False, id="70x14"),
)

# The key walk from tasks.md T17, in order. `空格` is swallowed by the splash
# (any key dismisses it), which is itself worth exercising. `Shift-Tab` and `v`
# are deliberately unbound keys — they must be ignored, not crash. Once `R`
# switches to the full-screen report, `1`/`N`/`v` are inert there and `?` opens
# help, so the trailing `/D01⏎` lands in help's dispatch and does nothing;
# `test_search_filters_the_list_by_item_id` covers the search for real.
KEY_WALK: tuple[tuple[str, str], ...] = (
    (" ", "空格"),
    ("j", "j"),
    ("k", "k"),
    ("\r", "回车"),
    ("\x1b", "Esc"),
    ("\t", "Tab"),
    ("\x1b[Z", "Shift-Tab"),
    ("R", "R"),
    ("1", "1"),
    ("N", "N"),
    ("v", "v"),
    ("?", "?"),
    ("/", "/"),
    ("D01\r", "搜索 D01 回车"),
)


# ---- fixture data (fake people, fake work; nothing from a real install) ----

def write_fixture(data_dir: Path) -> Path:
    """A data dir with enough shape to fill the dashboard: 6 轮到我 items plus
    one each of 等对方 / 暂缓 / 已完成, two of them with watch points so the
    来源 column and the detail pane have something to show."""
    data_dir.mkdir(parents=True, exist_ok=True)
    items = [
        {"id": "D01", "title": "确认下周发布范围", "kind": "决定", "priority": "P0", "status": "todo",
         "who": "Alice", "next": "回群里给结论", "context": "两个候选方案，差一句拍板",
         "created": "2026-11-28 09:00:00", "changed_at": "2026-12-01 20:10:00", "unread": True,
         "watch": [{"type": "lark_thread", "thread": "om_example_thread", "label": "发布排期"}],
         "watch_state": {"lark_thread:om_example_thread": {
             "summary": "Alice 在等你的结论", "ball_in_my_court": True,
             "recent": [{"time": "2026-12-01 20:05", "who": "Alice", "text": "方案二可以吗？"}]}},
         "history": [{"at": "2026-11-28 09:00:00", "by": "dbox", "note": "新建"}]},
        {"id": "D02", "title": "回 Bob 的接口问题", "kind": "回复", "priority": "P1", "status": "todo",
         "who": "Bob", "next": "把字段含义写清楚", "created": "2026-11-29 10:00:00",
         "changed_at": "2026-12-01 18:00:00",
         "watch": [{"type": "gh_pr", "repo": "example/widgets", "number": 12}],
         "watch_state": {}, "history": []},
        {"id": "D03", "title": "评审搜索改造方案", "kind": "评审", "priority": "P1", "status": "todo",
         "who": "王五", "next": "写两条意见", "created": "2026-11-29 11:00:00",
         "changed_at": "2026-11-30 09:00:00", "watch": [], "watch_state": {}, "history": []},
        {"id": "D04", "title": "跟进月度账单对不上", "kind": "跟进", "priority": "P2", "status": "todo",
         "who": "Alice", "next": "问清口径", "created": "2026-11-30 11:00:00",
         "changed_at": "2026-11-30 11:30:00", "watch": [], "watch_state": {}, "history": []},
        {"id": "D05", "title": "整理季度复盘提纲", "kind": "执行", "priority": "P2", "status": "todo",
         "who": "", "next": "列五个小标题", "created": "2026-11-30 12:00:00",
         "changed_at": "2026-11-30 12:00:00", "watch": [], "watch_state": {}, "history": []},
        {"id": "D06", "title": "决定要不要换日志方案", "kind": "决定", "priority": "P1", "status": "todo",
         "who": "Bob", "next": "对比两家成本", "created": "2026-11-30 13:00:00",
         "changed_at": "2026-12-01 09:00:00", "watch": [], "watch_state": {}, "history": []},
        {"id": "D07", "title": "等 Alice 给预算口径", "kind": "跟进", "priority": "P1",
         "status": "waiting", "who": "Alice", "next": "等回复", "created": "2026-11-27 09:00:00",
         "changed_at": "2026-11-29 09:00:00", "watch": [], "watch_state": {}, "history": []},
        {"id": "D08", "title": "下季度再看的采购需求", "kind": "决定", "priority": "P3",
         "status": "snoozed", "who": "王五", "next": "1 月再提", "created": "2026-11-20 09:00:00",
         "changed_at": "2026-11-20 09:00:00", "watch": [], "watch_state": {}, "history": []},
        {"id": "D09", "title": "已经回掉的排期问题", "kind": "回复", "priority": "P2",
         "status": "done", "who": "Bob", "next": "", "created": "2026-11-18 09:00:00",
         "changed_at": "2026-11-19 09:00:00", "watch": [], "watch_state": {}, "history": []},
    ]
    (data_dir / "items.json").write_text(
        json.dumps({"version": 1, "items": items, "last_refresh": "2026-12-01 20:30:00"},
                   ensure_ascii=False),
        encoding="utf-8")
    return data_dir


def child_env(home: Path) -> dict[str, str]:
    """A clean environment: `$HOME` and both XDG roots point into the test's own
    tmp dir, so the child can never read the developer's real
    `~/.config/dbox/config.toml` or write their real data dir. Every `DBOX_*`
    knob is dropped so the test doesn't inherit e.g. `DBOX_NO_SPLASH=1`."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("DBOX_")}
    env.update({
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "DBOX_NO_INIT": "1",
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "TERM": "xterm-256color",
        "LANG": "en_US.UTF-8",
        "LC_ALL": "en_US.UTF-8",
        "PYTHONIOENCODING": "utf-8",
    })
    (home / ".config").mkdir(parents=True, exist_ok=True)
    return env


def strip_ansi(raw: bytes) -> str:
    return _ANSI.sub("", raw.decode("utf-8", "replace")).replace("\r", "")


# ---- the pty harness ----

class Tui:
    """One `dbox tui` process attached to a pty of a fixed size."""

    def __init__(self, data_dir: Path, cols: int, rows: int, env: dict[str, str]) -> None:
        self.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "dbox", "--data", str(data_dir), "tui"],
            stdin=slave, stdout=slave, stderr=slave,
            cwd=str(REPO_ROOT), env=env, start_new_session=True,
        )
        os.close(slave)
        self._buf = bytearray()
        self._eof = False

    # -- output --
    def pump(self, seconds: float) -> None:
        """Read whatever the child has produced for up to `seconds`. Has to be
        called often: the pty buffer is small, and a child blocked on write
        would stop responding to keys."""
        deadline = time.monotonic() + seconds
        while True:
            left = deadline - time.monotonic()
            if left <= 0 or self._eof:
                return
            try:
                ready, _, _ = select.select([self.master], [], [], min(left, 0.05))
            except (OSError, ValueError):
                self._eof = True
                return
            if not ready:
                continue
            try:
                chunk = os.read(self.master, 65536)
            except OSError:  # EIO on macOS once the child closes its end
                self._eof = True
                return
            if not chunk:
                self._eof = True
                return
            self._buf += chunk

    def mark(self) -> int:
        return len(self._buf)

    def text(self, since: int = 0) -> str:
        return strip_ansi(bytes(self._buf[since:]))

    def wait_for(self, needle: str, timeout: float = 20.0, since: int = 0) -> None:
        deadline = time.monotonic() + timeout
        while True:
            if needle in self.text(since):
                return
            if self._eof or time.monotonic() >= deadline:
                tail = self.text(since)[-600:]
                raise AssertionError(
                    f"等不到 {needle!r}（eof={self._eof}, rc={self.proc.poll()}）；尾部输出：\n{tail}")
            self.pump(0.15)

    # -- input --
    def send(self, data: str, settle: float = 0.3) -> None:
        os.write(self.master, data.encode("utf-8"))
        # Esc needs the 25ms ESCDELAY to elapse before the next byte arrives,
        # or ncurses reads the pair as one escape sequence; `settle` covers that
        # and gives the child a frame to redraw.
        self.pump(settle)

    # -- teardown --
    def quit(self, timeout: float = 15.0) -> int:
        """Send `q`, drain until the process is gone, return its exit code."""
        if self.proc.poll() is None:
            try:
                os.write(self.master, b"q")
            except OSError:
                pass
        deadline = time.monotonic() + timeout
        while self.proc.poll() is None and time.monotonic() < deadline:
            self.pump(0.1)
        if self.proc.poll() is None:
            os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
            self.proc.wait(timeout=5)
            raise AssertionError(f"`dbox tui` 收到 q 后 {timeout}s 没退出；尾部输出：\n{self.text()[-600:]}")
        self.pump(0.3)  # whatever endwin() flushed on the way out
        return self.proc.returncode

    def close(self) -> None:
        if self.proc.poll() is None:
            try:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            self.proc.wait(timeout=5)
        try:
            os.close(self.master)
        except OSError:
            pass


@pytest.fixture
def tui(tmp_path: Path):
    """Factory for `Tui`s; kills anything still running at teardown so a failed
    assertion can't leave a curses process holding a pty."""
    started: list[Tui] = []
    data_dir = write_fixture(tmp_path / "data")
    env = child_env(tmp_path / "home")

    def _start(cols: int, rows: int) -> Tui:
        session = Tui(data_dir, cols, rows, env)
        started.append(session)
        return session

    _start.data_dir = data_dir  # type: ignore[attr-defined]
    _start.env = env  # type: ignore[attr-defined]
    try:
        yield _start
    finally:
        for session in started:
            session.close()


# ---- tests ----

@pytest.mark.parametrize("cols,rows,splash_marker,full_layout", SIZES)
def test_main_screen_is_really_painted_after_the_splash(
    tui, cols: int, rows: int, splash_marker: str, full_layout: bool
) -> None:
    """The regression guard. Everything asserted here is read from the bytes
    produced *after* the splash was dismissed, so a main loop that erases the
    screen and never flushes its child windows fails even though the splash
    (which draws straight onto stdscr) looked fine."""
    session = tui(cols, rows)
    session.wait_for(splash_marker)
    after_splash = session.mark()
    session.send(" ")                      # any key leaves the splash
    body_marker = "轮到我" if full_layout else "窗口太小"
    session.wait_for(body_marker, since=after_splash)

    body = session.text(since=after_splash)
    assert "Traceback" not in body
    if full_layout:
        ids = set(ITEM_ID_RE.findall(body))
        assert len(ids) >= 5, f"主界面只画出了 {sorted(ids)}，不到 5 个事项编号"
        assert "确认下周发布范围" in body     # a real row, not just the chrome
    assert session.quit() == 0
    assert "Traceback" not in session.text()


def test_main_screen_orders_items_by_priority_then_update(tui) -> None:
    session = tui(120, 42)
    session.wait_for("按任意键进入")
    after_splash = session.mark()
    session.send(" ")
    session.wait_for("轮到我", since=after_splash)
    rows = re.findall(r"\bP[0-2] D\d{2,3}\b", session.text(since=after_splash))
    assert rows[:6] == ["P0 D01", "P1 D02", "P1 D06", "P1 D03", "P2 D05", "P2 D04"]
    assert session.quit() == 0


@pytest.mark.parametrize("cols,rows,splash_marker,full_layout", SIZES)
def test_documented_key_walk_never_crashes(
    tui, cols: int, rows: int, splash_marker: str, full_layout: bool
) -> None:
    """tasks.md T17's key list, in order, at all three window sizes."""
    session = tui(cols, rows)
    session.wait_for(splash_marker)
    for data, _label in KEY_WALK:
        session.send(data)
        assert session.proc.poll() is None, (
            f"按 {_label} 之后 `dbox tui` 自己退了（rc={session.proc.returncode}）；"
            f"尾部输出：\n{session.text()[-600:]}")
    assert session.quit() == 0
    assert "Traceback" not in session.text()


def test_search_filters_the_list_by_item_id(tui) -> None:
    """Two bugs in one scenario, both invisible to unit tests:

    1. The prompt ran on the animation-ticked window, so `getstr()` timed out
       mid-word and the rest of what you typed went back to the command
       dispatcher — `/D01⏎` hit the `0` binding and *closed* D01.
    2. The terminal search matched the title only, so an item id — the one
       string printed on every row — found nothing.

    Asserted against the screen diff after `/`: the prompt has to echo the whole
    needle, the list has to be left showing the matched row, and nothing may
    have been closed along the way.
    """
    session = tui(120, 42)
    session.wait_for("按任意键进入")
    session.send(" ")
    session.wait_for("轮到我")
    assert "跟进月度账单对不上" in session.text()   # D04 starts out mid-list

    mark = session.mark()
    session.send("/")
    session.send("D04\r", settle=0.8)
    # `D04` is the 4th row to begin with, so seeing its row rebuilt means the
    # list really was re-filtered rather than left alone.
    session.wait_for("D04 跟进月度账单对不上", since=mark)

    after = session.text(since=mark)
    assert "搜索：D04" in after, "搜索框没收全 D04，字符被当命令吃掉了"
    assert "已关闭" not in after, "在搜索框里打字把事项关掉了"
    assert session.quit() == 0
    assert "Traceback" not in session.text()


def test_decision_panel_opens_and_esc_returns(tui) -> None:
    """Enter opens the decision panel (its own key bar appears), Esc goes back
    to the list's. Both key bars come from `keys.keybar()`, so this is also a
    check that the bar is redrawn on a mode switch rather than left stale."""
    session = tui(120, 42)
    session.wait_for("按任意键进入")
    session.send(" ")
    session.wait_for("轮到我")

    mark = session.mark()
    session.send("\r")
    session.wait_for("丢掉输入", since=mark)   # decision-only binding (curses only resends changed cells)

    mark = session.mark()
    session.send("\x1b", settle=0.5)
    session.wait_for("d 完成", since=mark)     # list-only binding
    assert session.quit() == 0
    assert "Traceback" not in session.text()


def test_help_screen_lists_every_binding(tui) -> None:
    session = tui(120, 42)
    session.wait_for("按任意键进入")
    session.send(" ")
    session.wait_for("轮到我")

    mark = session.mark()
    session.send("?", settle=0.5)
    session.wait_for("帮助", since=mark)
    help_text = session.text(since=mark)
    for label in ("决策", "生成选项", "关闭此项", "退出"):
        assert label in help_text, f"帮助屏少了「{label}」"
    assert session.quit() == 0
    assert "Traceback" not in session.text()


def test_tab_cycles_to_the_waiting_bucket(tui) -> None:
    """Tab walks 轮到我 → 执行中 → 等对方; the fixture's only 等对方 item has to
    show up there, which means the list was redrawn for the new tab."""
    session = tui(120, 42)
    session.wait_for("按任意键进入")
    session.send(" ")
    session.wait_for("轮到我")

    mark = session.mark()
    session.send("\t")
    session.send("\t", settle=0.5)
    session.wait_for("等 Alice 给预算口径", since=mark)
    assert session.quit() == 0
    assert "Traceback" not in session.text()


def test_regression_guard() -> None:
    """How `test_main_screen_is_really_painted_after_the_splash` was proved to
    catch the 12-02 blank-screen bug — recorded here rather than executed,
    because the proof is a destructive edit no test should make to the tree:

        git worktree add --detach /tmp/wt HEAD
        cp tests/test_tui_pty.py /tmp/wt/tests/
        # in /tmp/wt, drop the child-window flush at the end of App.draw():
        #   for win in self._wins:
        #       win.noutrefresh()
        cd /tmp/wt && python -m pytest -q tests/test_tui_pty.py -k painted
        git worktree remove --force /tmp/wt

    Result: `2 failed, 1 passed`. Both full-layout sizes fail with 「等不到
    '轮到我'」 — the post-splash screen is empty, exactly the symptom 479 unit
    tests could not see. 70x14 still passes, correctly: 「窗口太小」 is written
    straight onto `stdscr`, which the broken loop did refresh, so that size was
    never blank and is not evidence either way.
    """
    source = (REPO_ROOT / "dbox" / "tui" / "app.py").read_text(encoding="utf-8")
    assert "for win in self._wins:" in source and "win.noutrefresh()" in source

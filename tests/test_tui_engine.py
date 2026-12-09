"""界面只管显示，写操作全部交给执行引擎（默认内置引擎，`[engine] cmd` 可换成别的）。

用一个假引擎脚本记录收到的每次调用，检查 TUI 的每个写操作都只走引擎、不自己改 items.json。
"""
import json
import os
import stat
import sys
import time

import pytest

from dbox import db as db_mod
from dbox import engine as engine_mod
from dbox.store import Store
from dbox.tui import app as app_mod
from dbox.tui import keys

from _runs import finish_run, start_run

FAKE_ENGINE = r'''#!{python}
import json, os, sys
verb = sys.argv[-1]
payload = json.loads(sys.stdin.read() or "{{}}")
with open({log!r}, "a") as f:
    f.write(json.dumps({{"verb": verb, "payload": payload}}, ensure_ascii=False) + "\n")
mode = os.environ.get("FAKE_ENGINE_MODE", "ok")
if mode == "garbage":
    print("not json at all"); sys.exit(3)
if mode == "fail":
    print(json.dumps({{"ok": False, "message": "对方群发不进去"}}, ensure_ascii=False)); sys.exit(1)
if verb == "autopilot":
    on = payload.get("on")
    out = {{"ok": True, "on": bool(on), "since": "2026-12-02 19:02" if on else "",
           "level": payload.get("level", "safe") if on else "",
           "message": "托管已打开" if on else "托管已关闭：做了 1 件"}}
    if on is False:
        out["summary"] = ["托管 19:02 → 08:30：看了 3 次，做了 1 件", "  做了  D01  记一笔"]
    print(json.dumps(out, ensure_ascii=False)); sys.exit(0)
if verb == "interpret":
    print("progress line that must be ignored")
    print(json.dumps({{"ok": True, "message": "ok", "options": [
        {{"label": "按你说的先记一笔", "actions": [{{"type": "note", "text": payload["text"]}}]}}]}}, ensure_ascii=False))
else:
    print(json.dumps({{"ok": True, "message": "已执行：" + verb}}, ensure_ascii=False))
'''


@pytest.fixture
def engine(tmp_path):
    log = tmp_path / "calls.jsonl"
    script = tmp_path / "fake-engine"
    script.write_text(FAKE_ENGINE.format(python=sys.executable, log=str(log)))
    script.chmod(script.stat().st_mode | stat.S_IXUSR)

    def calls():
        if not log.exists():
            return []
        # 启动时界面会在后台查一次托管状态（autopilot {}），与被测动作无关
        return [c for c in (json.loads(line) for line in log.read_text().splitlines())
                if not (c["verb"] == "autopilot" and c["payload"] == {})]

    return {"cfg": {"engine": {"cmd": str(script), "timeout": 20}}, "calls": calls}


def _app(tmp_path, monkeypatch, cfg, options=None):
    monkeypatch.setenv("NO_COLOR", "1")
    data = tmp_path / "data"
    store = Store(data)
    store.save({"version": 1, "last_refresh": None,
                "items": [{"id": "D01", "title": "示例事项", "status": "todo", "next": "回复对方",
                           "watch": [], "watch_state": {}, "history": []}]})
    conn = db_mod.connect(data)
    app = app_mod.App(store, conn, cfg)
    if options is not None:
        monkeypatch.setattr(app_mod, "options_for", lambda vm: options)
    return app, store


def _settle(app, timeout=10.0):
    """Waits for every background engine call, then lets the frame loop pick it up."""
    deadline = time.time() + timeout
    while app.busy and time.time() < deadline:
        time.sleep(0.02)
    assert not app.busy, f"engine call still running: {app.busy}"
    app.poll_background()


def test_call_parses_last_json_line_and_rejects_garbage(engine, monkeypatch):
    reply = engine_mod.call(engine["cfg"], "interpret", {"item_id": "D01", "text": "记一笔"})
    assert reply["ok"] and reply["options"][0]["label"] == "按你说的先记一笔"
    monkeypatch.setenv("FAKE_ENGINE_MODE", "garbage")
    with pytest.raises(engine_mod.EngineError, match="没有给出结果"):
        engine_mod.call(engine["cfg"], "execute", {})
    with pytest.raises(engine_mod.EngineError, match="unknown engine verb"):
        engine_mod.call(engine["cfg"], "rm", {})


def test_missing_engine_is_an_error_not_a_hang(tmp_path):
    with pytest.raises(engine_mod.EngineError, match="不存在"):
        engine_mod.call({"engine": {"cmd": str(tmp_path / "nope")}}, "execute", {})


def test_enter_hands_the_option_to_the_engine_and_writes_nothing_itself(tmp_path, monkeypatch, engine):
    opts = [{"title": "改成等对方", "actions": [{"type": "status", "to": "waiting"}]}]
    app, store = _app(tmp_path, monkeypatch, engine["cfg"], opts)
    before = store.data_file.read_bytes()
    app.open_decision()
    app.confirm_option()
    assert app.mode == "list" and "D01" in app.busy
    _settle(app)
    [call] = engine["calls"]()
    assert call["verb"] == "execute" and call["payload"]["item_id"] == "D01"
    assert call["payload"]["option"] == {"label": "改成等对方", "actions": opts[0]["actions"]}
    assert store.data_file.read_bytes() == before       # the engine owns the data
    assert app.message == "✓ D01 已执行：execute"


def test_engine_failure_is_shown_not_swallowed(tmp_path, monkeypatch, engine):
    monkeypatch.setenv("FAKE_ENGINE_MODE", "fail")
    app, _ = _app(tmp_path, monkeypatch, engine["cfg"],
                  [{"title": "回复对方", "actions": [{"type": "reply", "text": "收到"}]}])
    app.open_decision()
    app.confirm_option()
    _settle(app)
    assert app.message == "✗ D01 没有执行：对方群发不进去"


@pytest.mark.parametrize("method, action", [
    ("close_item", {"type": "status", "to": "done"}),
    ("mark_done", {"type": "status", "to": "done"}),
    ("mark_waiting", {"type": "status", "to": "waiting"}),
    ("restore", {"type": "status", "to": "todo"}),
])
def test_status_keys_go_through_the_engine(tmp_path, monkeypatch, engine, method, action):
    app, store = _app(tmp_path, monkeypatch, engine["cfg"], [])
    getattr(app, method)()
    _settle(app)
    [call] = engine["calls"]()
    assert call["verb"] == "execute" and call["payload"]["option"]["actions"] == [action]
    assert store.load(force=True)["items"][0]["status"] == "todo"


def test_snooze_asks_for_a_time_and_passes_it_through(tmp_path, monkeypatch, engine):
    app, _ = _app(tmp_path, monkeypatch, engine["cfg"], [])
    app.snooze("")
    assert "要写暂缓到什么时候" in app.message and engine["calls"]() == []
    app.snooze(" 明天 10:00 ")
    _settle(app)
    [call] = engine["calls"]()
    assert call["payload"]["option"]["actions"] == [{"type": "snooze", "text": "明天 10:00"}]


def test_without_engine_cmd_the_builtin_engine_is_called(tmp_path):
    argv = engine_mod._argv({"data_dir": str(tmp_path)})
    assert argv[:3] == [sys.executable, "-m", "dbox"] and argv[-1] == "engine"
    assert argv[argv.index("--data") + 1] == str(tmp_path)


def test_g_asks_the_engine_for_options(tmp_path, monkeypatch, engine):
    app, _ = _app(tmp_path, monkeypatch, engine["cfg"], [])
    app.generate_options()
    _settle(app)
    assert engine["calls"]()[-1] == {"verb": "suggest", "payload": {"item_id": "D01"}}


def test_screen_picks_up_writes_from_other_processes(tmp_path, monkeypatch):
    app, store = _app(tmp_path, monkeypatch, {})
    assert app.maybe_reload() is False
    data = store.load(force=True)
    data["items"][0]["title"] = "被 autocron 改了"
    time.sleep(0.01)
    store.save(data)
    os.utime(store.data_file, (time.time() + 5, time.time() + 5))
    assert app.maybe_reload() is True
    assert app.rows[0].item.title == "被 autocron 改了"


def test_opening_a_report_clears_new_report(tmp_path, monkeypatch):
    app, _ = _app(tmp_path, monkeypatch, {})
    rid = start_run(app.store.data_dir, "D01", "查一下", started_at="2026-12-02 10:00")
    finish_run(app.store.data_dir, rid, finished_at="2026-12-02 10:05", report_json="{}")
    app.reload()
    assert app.rows[0].tag == "new_report"
    app.open_report()
    app.reload()
    assert app.rows[0].tag == ""


def test_keys_follow_the_legacy_tui_and_ignore_case():
    legacy = {"i": "freeform", "r": "reply", "d": "mark_done", "w": "mark_waiting", "s": "snooze",
              "t": "restore", "m": "set_next", "p": "set_priority", "e": "set_due", "x": "toggle_archive",
              "o": "open_links", "a": "add_item", "g": "generate_options", "v": "toggle_expand",
              "u": "refresh", "/": "search", "?": "help", "q": "quit", "j": "move_down", "k": "move_up",
              "h": "focus_list", "l": "focus_detail", "]": "next_tab", "[": "prev_tab", "\n": "open_decision"}
    for key, handler in legacy.items():
        assert keys.handler_for("list", key) == handler, key
        assert keys.handler_for("list", key.upper()) == handler, key.upper()   # 大小写同一个动作
    assert keys.handler_for("list", "n") is None and keys.handler_for("list", "N") is None
    bar = keys.keybar("list", 400)
    # 唯一的大写键是 B（全权托管，12-03 起与 b 区分）
    assert not any(c.isupper() for c in bar if c.isascii() and c.isalpha() and c not in "TabB")


def test_long_report_scrolls_instead_of_being_cut(tmp_path, monkeypatch):
    app, _ = _app(tmp_path, monkeypatch, {})
    report = {"summary": "结论", "findings": [f"发现第 {i} 条" for i in range(60)]}
    rid = start_run(app.store.data_dir, "D01", "查一下", started_at="2026-12-02 10:00")
    finish_run(app.store.data_dir, rid, finished_at="2026-12-02 10:05",
                      report_json=json.dumps(report, ensure_ascii=False))
    app.reload()
    vm = app.rows[0]

    class Win:
        def __init__(self):
            self.text = {}
        def getmaxyx(self):
            return (20, 80)
        def erase(self):
            self.text = {}
        def addstr(self, y, x, s, *a):
            self.text[y] = self.text.get(y, "") + s
        def addnstr(self, y, x, s, n, *a):
            self.addstr(y, x, s[:n])

    monkeypatch.setattr(app_mod.widgets, "addstr", lambda win, y, x, s, attr=0: win.addstr(y, x, s))
    monkeypatch.setattr(app_mod.widgets, "breadcrumb", lambda win, y, x, w, crumb, right="", attr=0: win.addstr(y, x, right))
    win = Win()
    assert app_mod.draw_report(win, vm, vm.run, scroll=0) == 0
    assert "1/" in win.text[0] and "翻页" in win.text[0]
    assert not any("发现第 59 条" in v for v in win.text.values())
    used = app_mod.draw_report(win, vm, vm.run, scroll=10_000)   # clamped to the last page
    assert used > 0 and any("发现第 59 条" in v for v in win.text.values())
    assert keys.handler_for("report", "j") == "report_down"
    assert keys.handler_for("report", " ") == "report_page"


def test_two_calls_finishing_together_both_reach_the_screen(tmp_path, monkeypatch, engine):
    app, _ = _app(tmp_path, monkeypatch, engine["cfg"], [])
    app._worker_messages += ["✓ D01 已执行：a", "✓ D02 已执行：b"]
    app._dirty = True
    assert app.poll_background()
    assert "D01" in app.message and "D02" in app.message


def test_background_reload_keeps_the_cursor_on_the_same_item(tmp_path, monkeypatch):
    app, store = _app(tmp_path, monkeypatch, {})
    data = store.load(force=True)
    data["items"].append({"id": "D02", "title": "第二件", "status": "todo", "watch": [], "history": []})
    store.save(data)
    app.reload()
    app.sel = [r.item.id for r in app.visible_rows()].index("D02")
    app.open_decision()
    # another process inserts an item that sorts in front of D02
    data = store.load(force=True)
    data["items"].insert(0, {"id": "D00", "title": "插队的", "status": "todo", "priority": "P0",
                             "watch": [], "history": []})
    store.save(data)
    app.reload()
    assert app.current().item.id == "D02" and app.mode == "decision"


def test_item_leaving_the_tab_closes_the_decision_panel_instead_of_switching(tmp_path, monkeypatch):
    app, store = _app(tmp_path, monkeypatch, {})
    data = store.load(force=True)
    data["items"].append({"id": "D02", "title": "第二件", "status": "todo", "watch": [], "history": []})
    store.save(data)
    app.reload()
    app.sel = [r.item.id for r in app.visible_rows()].index("D01")
    app.open_decision()
    data = store.load(force=True)
    data["items"][0]["status"] = "done"           # the Lark bot closed D01 meanwhile
    store.save(data)
    app.reload()
    assert app.mode == "list" and "D01 刚被别处改动" in app.message


def test_second_i_while_first_is_running_does_not_drop_the_first(tmp_path, monkeypatch, engine):
    app, _ = _app(tmp_path, monkeypatch, engine["cfg"], [{"title": "原来的选项", "actions": [{"type": "note"}]}])
    real_call = engine_mod.call
    gate = __import__("threading").Event()
    monkeypatch.setattr(engine_mod, "call", lambda cfg, verb, payload, **kw: (gate.wait(5), real_call(cfg, verb, payload, **kw))[1])
    app.freeform("第一次写的决定")
    app.freeform("又写了一句")                     # refused: the first is still running
    assert "等它结束" in app.message
    gate.set()
    _settle(app)
    assert app.interpreted["D01"]["text"] == "第一次写的决定"


def test_long_text_is_split_into_bullets_not_one_block():
    text = ("针对 Alice 12-01 的写权限设计，检查现状：1) 估算 报价 的实现量；"
            "2) 判断能否赶上 周五上线；3) 查明 影响范围。完成后回复 Alice。")
    segs = app_mod._segments(text)
    assert segs[0].startswith("针对 Alice") and segs[1].startswith("1)") and segs[2].startswith("2)")
    assert segs[-1] == "完成后回复 Alice"
    rows = app_mod._bullets(text, 60)
    assert all(r[0].startswith(("· ", "  ")) for r in rows) and len([r for r in rows if r[0].startswith("· ")]) == len(segs)


def test_markdown_table_in_a_message_reads_as_rows():
    msg = "**整体进展** | 事项 | 状态 | |---|---| | 修复 | 已合并 |"
    assert app_mod._segments(msg) == ["整体进展", "事项 · 状态", "修复 · 已合并"]


def test_g_while_typed_decision_is_running_does_not_drop_it(tmp_path, monkeypatch, engine):
    app, _ = _app(tmp_path, monkeypatch, engine["cfg"], [{"title": "原来的选项", "actions": [{"type": "note"}]}])
    real_call = engine_mod.call
    gate = __import__("threading").Event()
    monkeypatch.setattr(engine_mod, "call", lambda cfg, verb, payload, **kw: (gate.wait(5), real_call(cfg, verb, payload, **kw))[1])
    app.freeform("写的决定")
    app.generate_options()                         # refused: the interpret is still running
    assert "等它结束" in app.message
    gate.set()
    _settle(app)
    assert app.interpreted["D01"]["text"] == "写的决定"


def test_typed_decision_frees_the_user_then_waits_for_confirmation(tmp_path, monkeypatch, engine):
    app, _ = _app(tmp_path, monkeypatch, engine["cfg"],
                  [{"title": "原来的选项", "actions": [{"type": "note", "text": "旧"}]}])
    app.open_decision()
    app.freeform("先记一笔，明天再说")
    assert app.mode == "list"                   # 12-02：落成期间可以去处理别的事
    assert "D01" in app.busy
    _settle(app)
    assert app.rows[0].tag == "pending_confirm" and "待你确认" in app.message
    app.open_decision()
    assert [o["title"] for o in app.current_options()] == ["按你说的先记一笔"]
    app.confirm_option()
    _settle(app)
    execute = engine["calls"]()[-1]
    assert execute["verb"] == "execute" and execute["payload"]["origin"] == "先记一笔，明天再说"
    assert execute["payload"]["option"]["actions"] == [{"type": "note", "text": "先记一笔，明天再说"}]
    assert "D01" not in app.interpreted


def _pending_row(app, text="查一下再说"):
    opts = [{"label": "按你写的查一下", "actions": [{"type": "run", "text": text}]}]
    cur = app.conn.execute(
        "INSERT INTO generations (item_id, basis_hash, kind, instruction, options_json, created_at) "
        "VALUES ('D01', 'h', 'interpret', ?, ?, '2026-12-02 15:00')", (text, json.dumps(opts, ensure_ascii=False)))
    app.conn.commit()
    return cur.lastrowid


def test_pending_typed_decision_survives_restart_and_esc_keeps_it(tmp_path, monkeypatch, engine):
    app, store = _app(tmp_path, monkeypatch, engine["cfg"], [{"title": "原来的选项", "actions": [{"type": "note"}]}])
    gid = _pending_row(app)
    app.reload()                                # e.g. a fresh `dbox-next`, or the legacy TUI wrote it
    assert app.rows[0].tag == "pending_confirm" and app.stats.pending == 1
    app.open_decision()
    assert app.current_options()[0]["title"] == "按你写的查一下"
    app.back()                                  # Esc only leaves the panel
    assert app.current_options()[0]["title"] == "按你写的查一下"
    app.open_decision()
    app.confirm_option()
    _settle(app)
    assert engine["calls"]()[-1]["payload"]["origin"] == "查一下再说"
    assert app.conn.execute("SELECT consumed FROM generations WHERE id=?", (gid,)).fetchone()[0] == 1


def test_c_discards_the_typed_decision(tmp_path, monkeypatch, engine):
    app, _ = _app(tmp_path, monkeypatch, engine["cfg"], [{"title": "原来的选项", "actions": [{"type": "note"}]}])
    gid = _pending_row(app)
    app.reload()
    app.open_decision()
    app.discard_decision()
    assert app.current_options()[0]["title"] == "原来的选项"
    assert app.conn.execute("SELECT consumed FROM generations WHERE id=?", (gid,)).fetchone()[0] == 1
    assert engine["calls"]() == []
    assert keys.handler_for("decision", "c") == "discard_decision"
    assert keys.handler_for("decision", "\x1b") == "back"


def test_busy_row_shows_a_spinner_tag(tmp_path, monkeypatch):
    app, _ = _app(tmp_path, monkeypatch, {})

    class Win:
        rows = {}
        def getmaxyx(self): return (20, 80)
        def erase(self): pass
    captured = []
    monkeypatch.setattr(app_mod.widgets, "draw_panel", lambda *a, **k: None)
    monkeypatch.setattr(app_mod.widgets, "inner_rect", lambda win: (1, 1, 18, 78))
    monkeypatch.setattr(app_mod.widgets, "addstr", lambda *a, **k: None)
    monkeypatch.setattr(app_mod.widgets, "list_row", lambda win, y, x, w, left, tag="", **k: captured.append(tag))
    app_mod.draw_list(Win(), app.rows, 0, "轮到我", 0.0, {"D01": "正在执行…"})
    assert captured and "处理中" in captured[0]


def test_detail_shows_report_conclusion_and_how_to_open_it(tmp_path, monkeypatch):
    app, _ = _app(tmp_path, monkeypatch, {})
    rid = start_run(app.store.data_dir, "D01", "查一下", started_at="2026-12-02 10:00")
    finish_run(app.store.data_dir, rid, finished_at="2026-12-02 10:05",
                      report_json=json.dumps({"summary": "已核实：数字对得上。建议今天放行",
                                              "findings": ["a", "b"]}, ensure_ascii=False))
    app.reload()
    text = "\n".join(t for t, _ in app_mod._detail_lines(app.rows[0], app.conn, 80, 0.0, None))
    assert "● 新报告 · 结论" in text and "已核实：数字对得上" in text
    assert "回车进决策面板看完整报告（发现 2 条）" in text
    full = "\n".join(t for t, _ in app_mod._detail_lines(app.rows[0], app.conn, 80, 0.0, None, full_report=True))
    assert "发现" in full and "· a" in full or "a" in full
    app.open_decision()                         # 报告在决策面板里看，打开即算看过
    app.reload()
    assert app.rows[0].tag != "new_report"


def _waiting_item(history_by="kan", last_who="小王", last_time="2026-12-02 15:00", kan_at="2026-12-02 14:00"):
    return {"id": "D02", "title": "等小王回", "status": "waiting", "watch": [], "history":
            [{"at": kan_at, "by": history_by, "note": "轮到我 → 等对方"}],
            "watch_state": {"lark_chat:x": {"kind": "lark", "recent": [
                {"time": "2026-12-02 13:00", "who": "Kan", "kan": True, "text": "麻烦看下"},
                {"time": last_time, "who": last_who, "kan": last_who == "Kan", "text": "好了"}]}}}


@pytest.mark.parametrize("item, back", [
    (_waiting_item(), True),                                         # 对方 15:00 回了，你 14:00 之后没动
    (_waiting_item(kan_at="2026-12-02 15:30"), False),               # 你 15:30 已经处理过
    (_waiting_item(last_who="Kan"), False),                          # 最后一条是你自己发的
    (_waiting_item(history_by="agent", kan_at="2026-12-02 15:30"), True),  # agent 动过不算你动过
])
def test_reply_from_the_other_side_brings_a_waiting_item_back(tmp_path, monkeypatch, item, back):
    app, store = _app(tmp_path, monkeypatch, {})
    data = store.load(force=True)
    data["items"].append(item)
    store.save(data)
    app.reload()
    todo = [r.item.id for r in app_mod.rows_for_tab(app.rows, "todo")]
    waiting = [r.item.id for r in app_mod.rows_for_tab(app.rows, "waiting")]
    assert ("D02" in todo) is back and ("D02" in waiting) is (not back)
    row = next(r for r in app.rows if r.item.id == "D02")
    assert "等你回" not in row.tag_label
    assert row.tag_label.endswith("对方回了" if back else "等对方")


def test_claude_runs_spin_with_claudes_star(monkeypatch):
    from dbox.tui import anim
    monkeypatch.delenv("DBOX_NO_ANIM", raising=False)
    frames = {anim.spinner(t * anim.PERIOD_MS / 1000, "claude-opus-5-5") for t in range(12)}
    assert frames <= set(anim.CLAUDE_FRAMES) and "✻" in frames
    assert anim.spinner(0.0, "gpt-6") in theme_frames()


def theme_frames():
    from dbox.tui import theme
    return theme.spinner_frames()


def test_options_made_before_the_last_report_are_regenerated_on_open(tmp_path, monkeypatch, engine):
    app, _ = _app(tmp_path, monkeypatch, engine["cfg"])
    app.conn.execute("INSERT INTO generations (item_id, basis_hash, kind, options_json, created_at) "
                     "VALUES ('D01', 'h', 'suggest', ?, '2026-12-02 10:00')",
                     (json.dumps([{"label": "派 agent 查一下", "actions": [{"type": "run", "text": "查"}]}],
                                 ensure_ascii=False),))
    app.conn.commit()
    rid = start_run(app.store.data_dir, "D01", "查", started_at="2026-12-02 10:01")
    finish_run(app.store.data_dir, rid, finished_at="2026-12-02 10:20", report_json="{}")
    app.reload()
    assert app.rows[0].options_stale
    text = "\n".join(t for t, _ in app_mod._detail_lines(app.rows[0], app.conn, 80, 0.0, None))
    assert "执行前出的" in text
    app.open_decision()
    assert app.mode == "list" and "D01" in app.busy         # 后台重出，人留在列表不被困住
    _settle(app)
    assert engine["calls"]()[-1] == {"verb": "suggest", "payload": {"item_id": "D01"}}


def test_fresh_options_are_not_regenerated(tmp_path, monkeypatch, engine):
    app, _ = _app(tmp_path, monkeypatch, engine["cfg"])
    rid = start_run(app.store.data_dir, "D01", "查", started_at="2026-12-02 10:01")
    finish_run(app.store.data_dir, rid, finished_at="2026-12-02 10:20", report_json="{}")
    app.conn.execute("INSERT INTO generations (item_id, basis_hash, kind, options_json, created_at) "
                     "VALUES ('D01', 'h', 'suggest', ?, '2026-12-02 10:30')",
                     (json.dumps([{"label": "关掉", "actions": [{"type": "status", "to": "done"}]}],
                                 ensure_ascii=False),))
    app.conn.commit()
    app.reload()
    assert not app.rows[0].options_stale
    app.open_decision()
    assert not app.busy and engine["calls"]() == []


def test_background_failure_reads_as_a_sentence(tmp_path, monkeypatch, engine):
    app, _ = _app(tmp_path, monkeypatch, engine["cfg"])
    def boom(*a, **k):
        raise engine_mod.EngineError("执行引擎 60 秒没有返回")
    monkeypatch.setattr(engine_mod, "call", boom)
    app.refresh()
    _settle(app)
    assert app.message == "✗ 刷新没有完成：执行引擎 60 秒没有返回"


def test_down_past_the_last_option_scrolls_the_panel(tmp_path, monkeypatch):
    opts = [{"title": "一", "actions": [{"type": "note"}]}, {"title": "二", "actions": [{"type": "note"}]}]
    app, _ = _app(tmp_path, monkeypatch, {}, opts)
    app.open_decision()
    app.decision_down()
    assert app.decision_sel == 1 and app.decision_off == 0
    app.decision_down()                          # 已是最后一个选项：往下滚，不卡住
    assert app.decision_sel == 1 and app.decision_off == app_mod.DECISION_STEP
    app.decision_up()                            # 先滚回去
    assert app.decision_off == 0 and app.decision_sel == 1
    app.decision_up()
    assert app.decision_sel == 0


def test_trackpad_scrolls_the_pane_under_the_pointer(tmp_path, monkeypatch):
    app, store = _app(tmp_path, monkeypatch, {}, [{"title": "一", "actions": [{"type": "note"}]}])
    data = store.load(force=True)
    data["items"].append({"id": "D02", "title": "二", "status": "todo", "watch": [], "history": []})
    store.save(data)
    app.reload()
    app._right_x = 60
    app.wheel(True, x=10)                        # 左栏：移动选中
    assert app.sel == 1
    app.wheel(True, x=80)                        # 右栏：滚详情
    assert app.detail_off == 3
    app.open_decision()
    app.wheel(True, x=80)
    assert app.decision_off == 3


def test_refresh_works_from_every_panel():
    for ctx in ("list", "decision", "report"):
        assert keys.handler_for(ctx, "u") == "refresh" and keys.handler_for(ctx, "U") == "refresh"
    assert "u 刷新" in keys.keybar("decision", 200)


def test_wheel_over_header_or_tabs_does_nothing(tmp_path, monkeypatch):
    app, store = _app(tmp_path, monkeypatch, {})
    data = store.load(force=True)
    data["items"].append({"id": "D02", "title": "二", "status": "todo", "watch": [], "history": []})
    store.save(data)
    app.reload()
    app._right_x, app._panel_rows = 60, (8, 40)
    tab, sel = app.tab, app.sel
    app.wheel(True, x=10, y=2)                   # 页头
    app.wheel(True, x=10, y=7)                   # 分类栏
    app.wheel(True, x=10, y=41)                  # 底栏
    assert (app.tab, app.sel, app.detail_off) == (tab, sel, 0)
    app.wheel(True, x=10, y=12)                  # 列表区才动
    assert app.sel == 1


@pytest.mark.parametrize("seq, want", [
    ("[<65;10;12M", (True, 9, 11)),
    ("[<64;3;4M", (False, 2, 3)),
    ("[Ma*,", (True, 9, 11)),
    ("[<0;10;12M", None),          # 普通点击：不当滚轮
    ("[A", None),                  # 方向键之类：不当滚轮
])
def test_wheel_sequences_are_parsed_not_typed(seq, want):
    assert app_mod.parse_wheel(seq) == want


def test_arrow_keys_leave_a_busy_panel_instead_of_freezing(tmp_path, monkeypatch):
    app, store = _app(tmp_path, monkeypatch, {}, [{"title": "一", "actions": [{"type": "note"}]}])
    data = store.load(force=True)
    data["items"].append({"id": "D02", "title": "二", "status": "todo", "watch": [], "history": []})
    store.save(data)
    app.reload()
    app.open_decision()
    app.busy[app.current().item.id] = "agent 正在按最新报告重新出选项…"
    app.decision_down()
    assert app.mode == "list" and app.sel == 1


def test_a_long_burst_of_wheel_events_never_types_keys():
    burst = "[<65;10;12M" + "".join("\x1b[<65;10;12M" for _ in range(30)) + "\x1b[<64;40;20M"
    events = app_mod.parse_wheels(burst)
    assert len(events) == 32 and events[-1] == (False, 39, 19)


def test_control_characters_never_reach_an_item(tmp_path, monkeypatch, engine):
    assert app_mod.clean_input("\x1b[<65;1下一步\x7f ") == "[<65;1下一步"
    app, _ = _app(tmp_path, monkeypatch, engine["cfg"], [])
    app.set_next("\x1b")                       # 只剩控制字符 → 什么都不做
    assert engine["calls"]() == []


def test_b_toggles_hosted_mode_and_shows_what_happened(tmp_path, monkeypatch, engine):
    app, _ = _app(tmp_path, monkeypatch, engine["cfg"], [])
    app.toggle_hosted()
    _settle(app)
    assert engine["calls"]()[-1] == {"verb": "autopilot", "payload": {"on": True}}
    assert app.hosted_since == "2026-12-02 19:02" and app.stats.hosted == "12-02 19:02"
    (left, _), = app_mod.header_lines(app.stats, now=0.0)
    assert left.startswith("托管中 · 自 12-02 19:02 起")
    app.toggle_hosted()
    _settle(app)
    assert engine["calls"]()[-1] == {"verb": "autopilot", "payload": {"on": False}}
    assert app.mode == "summary" and "D01" in "\n".join(app.summary_lines)
    assert app.hosted_since == ""
    app.back()
    assert app.mode == "list" and app.summary_lines == []
    assert keys.handler_for("list", "b") == "toggle_hosted"


def test_capital_b_is_full_hosted_and_switches_tiers(tmp_path, monkeypatch, engine):
    assert keys.handler_for("list", "B") == "toggle_hosted_full"
    assert keys.handler_for("decision", "B") == "toggle_hosted_full"
    assert keys.handler_for("list", "D") == "mark_done"          # 其余字母仍不分大小写
    app, _ = _app(tmp_path, monkeypatch, engine["cfg"], [])
    app.toggle_hosted_full()                                     # B：没托管 → 打开全权
    _settle(app)
    assert engine["calls"]()[-1] == {"verb": "autopilot", "payload": {"on": True, "level": "full"}}
    assert app.hosted_level == "full" and app.stats.hosted_level == "full"
    (left, _), = app_mod.header_lines(app.stats, now=0.0)
    assert left.startswith("全权托管 B · 自 12-02 19:02 起")
    assert dict(app_mod.header_block(app.stats, now=0.0))["agent"].startswith("全权托管 B · 自 12-02 19:02 起（B 关闭）")
    app.toggle_hosted()                                          # 开着 B 按 b → 换成 b，不关闭
    _settle(app)
    assert engine["calls"]()[-1] == {"verb": "autopilot", "payload": {"on": True}}
    assert app.hosted_level == "safe" and app.hosted_since
    app.toggle_hosted_full()                                     # 再按 B → 换回全权
    _settle(app)
    app.toggle_hosted_full()                                     # 同档再按 → 关闭
    _settle(app)
    assert engine["calls"]()[-1] == {"verb": "autopilot", "payload": {"on": False}}
    assert app.hosted_since == "" and app.hosted_level == "" and app.mode == "summary"


def test_full_hosted_on_an_engine_without_levels_says_so(tmp_path, monkeypatch, engine):
    app, _ = _app(tmp_path, monkeypatch, engine["cfg"], [])
    real_call = engine_mod.call

    def old_engine(cfg, verb, payload, **kw):
        reply = real_call(cfg, verb, payload, **kw)
        reply.pop("level", None)
        return reply

    monkeypatch.setattr(engine_mod, "call", old_engine)
    app.toggle_hosted_full()
    _settle(app)
    assert app.hosted_level == "safe" and "不支持全权托管" in app.message


def test_ui_speaks_english_with_dbox_lang_en(tmp_path, monkeypatch):
    monkeypatch.setenv("DBOX_LANG", "en")
    from dbox.i18n import tr
    assert tr("轮到我", "My turn") == "My turn"
    stats = app_mod.HeaderStats(pending=2, last_refresh="09:00", clock="12-02 09:01")
    (left, right), = app_mod.header_lines(stats, now=0.0)
    assert left.startswith("agent idle") and "pending 2" in left and right.startswith("refreshed")
    assert app_mod.kind_label("决定") == "decide"
    monkeypatch.setenv("DBOX_LANG", "zh")
    assert app_mod.kind_label("决定") == "决定"


def test_late_startup_query_does_not_undo_a_toggle(tmp_path, monkeypatch, engine):
    app, _ = _app(tmp_path, monkeypatch, engine["cfg"], [])
    _settle(app)
    real_call = engine_mod.call

    def query_while_user_toggles(cfg, verb, payload, **kw):
        if verb == "autopilot" and payload == {}:
            app._hosted_epoch += 1            # 查询还没回来，用户已经按了 b
            app.hosted_since = "2026-12-02 19:02"
        return real_call(cfg, verb, payload, **kw)

    monkeypatch.setattr(engine_mod, "call", query_while_user_toggles)
    app._query_hosted()                       # 晚到的「未托管」不能覆盖切换结果
    assert app.hosted_since == "2026-12-02 19:02"


def test_reload_skips_a_tick_when_the_db_is_locked(tmp_path, monkeypatch):
    import sqlite3
    app, store = _app(tmp_path, monkeypatch, {})
    data = store.load(force=True)
    data["items"][0]["title"] = "别的进程正在写"
    time.sleep(0.01)
    store.save(data)
    os.utime(store.data_file, (time.time() + 5, time.time() + 5))

    def locked():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(app, "reload", locked)
    assert app.maybe_reload() is False  # no crash; the next idle tick retries


def test_running_item_shows_only_under_running_not_my_turn(tmp_path, monkeypatch):
    app, _ = _app(tmp_path, monkeypatch, {})
    app.reload()
    assert "D01" in [r.item.id for r in app_mod.rows_for_tab(app.rows, "todo")]
    start_run(app.store.data_dir, "D01", "查一下", started_at="2026-12-09 10:00")
    app.reload()
    assert "D01" not in [r.item.id for r in app_mod.rows_for_tab(app.rows, "todo")]
    assert "D01" in [r.item.id for r in app_mod.rows_for_tab(app.rows, "running")]
    assert app_mod.tab_counts(app.rows)["todo"] == len(app_mod.rows_for_tab(app.rows, "todo"))


def test_run_steps_list_the_tool_calls_the_engine_run_made(tmp_path, monkeypatch):
    app, _ = _app(tmp_path, monkeypatch, {})
    rid = start_run(app.store.data_dir, "D01", "查一下", started_at="2026-12-09 10:00")
    app.reload()
    run = app.rows[0].run
    with open(run.log_path, "w", encoding="utf-8") as f:
        f.write(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Bash", "input": {"command": "gh pr view 7"}}]}}) + "\n")
        f.write("not json\n")
    steps = app_mod.run_steps(run, app.store.data_dir)
    assert [label for _, _, label in steps] == ["Bash: gh pr view 7", "等待结果"]
    finish_run(app.store.data_dir, rid, finished_at="2026-12-09 10:05", report_json="{}")
    app.reload()
    assert [label for _, _, label in app_mod.run_steps(app.rows[0].run)] == ["Bash: gh pr view 7"]

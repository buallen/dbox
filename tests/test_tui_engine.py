"""`[engine] cmd`：界面只管显示，写操作全部交给外部执行引擎（12-02 把新版接到真实业务上）。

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
        return [json.loads(line) for line in log.read_text().splitlines()]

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
    assert not engine_mod.enabled({}) and not engine_mod.enabled({"engine": {"cmd": ""}})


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


def test_typed_decision_becomes_options_then_enter_executes_them(tmp_path, monkeypatch, engine):
    app, _ = _app(tmp_path, monkeypatch, engine["cfg"],
                  [{"title": "原来的选项", "actions": [{"type": "note", "text": "旧"}]}])
    app.freeform("先记一笔，明天再说")
    assert app.mode == "decision"
    _settle(app)
    opts = app.current_options()
    assert [o["title"] for o in opts] == ["按你说的先记一笔"]
    app.confirm_option()
    _settle(app)
    execute = engine["calls"]()[-1]
    assert execute["verb"] == "execute"
    assert execute["payload"]["origin"] == "先记一笔，明天再说"
    assert execute["payload"]["option"]["actions"] == [{"type": "note", "text": "先记一笔，明天再说"}]
    assert "D01" not in app.interpreted


def test_esc_discards_typed_decision(tmp_path, monkeypatch, engine):
    app, _ = _app(tmp_path, monkeypatch, engine["cfg"], [{"title": "原来的选项", "actions": [{"type": "note"}]}])
    app.freeform("算了")
    _settle(app)
    assert app.current_options()[0]["title"] == "按你说的先记一笔"
    app.back()
    assert app.current_options()[0]["title"] == "原来的选项"


def test_freeform_without_engine_says_so_instead_of_pretending(tmp_path, monkeypatch):
    app, _ = _app(tmp_path, monkeypatch, {}, [])
    app.freeform("记一笔")
    assert "需要配置执行引擎" in app.message and not app.busy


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
    rid = db_mod.start_run(app.conn, "D01", "查一下", started_at="2026-12-02 10:00")
    db_mod.finish_run(app.conn, rid, result_status="ok", finished_at="2026-12-02 10:05", report_json="{}")
    app.reload()
    assert app.rows[0].tag == "new_report"
    app.open_report()
    app.reload()
    assert app.rows[0].tag == ""


def test_new_list_keys_are_bound():
    assert keys.handler_for("list", "i") == "freeform"
    assert keys.handler_for("list", "t") == "restore"
    assert keys.handler_for("list", "r") == "refresh"


def test_long_report_scrolls_instead_of_being_cut(tmp_path, monkeypatch):
    app, _ = _app(tmp_path, monkeypatch, {})
    report = {"summary": "结论", "findings": [f"发现第 {i} 条" for i in range(60)]}
    rid = db_mod.start_run(app.conn, "D01", "查一下", started_at="2026-12-02 10:00")
    db_mod.finish_run(app.conn, rid, result_status="ok", finished_at="2026-12-02 10:05",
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


def test_abandoned_typed_decision_does_not_come_back_late(tmp_path, monkeypatch, engine):
    app, _ = _app(tmp_path, monkeypatch, engine["cfg"], [{"title": "原来的选项", "actions": [{"type": "note"}]}])
    real_call = engine_mod.call
    gate = __import__("threading").Event()

    def slow_call(cfg, verb, payload, **kw):
        gate.wait(5)
        return real_call(cfg, verb, payload, **kw)

    monkeypatch.setattr(engine_mod, "call", slow_call)
    app.freeform("说错了")
    app.back()                                     # Esc while the engine is still thinking
    gate.set()
    _settle(app)
    assert "D01" not in app.interpreted
    assert app.current_options()[0]["title"] == "原来的选项"
    assert "迟到的结果已丢弃" in app.message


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

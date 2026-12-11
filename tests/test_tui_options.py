"""TUI side of options: rows read the engine's generations, the decision
panel renders them, `g` is bound (the `g` engine call itself is covered in
tests/test_tui_engine.py)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from dbox import db as db_mod
from dbox.agents import options as options_mod
from dbox.models import Item
from dbox.store import Store
from dbox.tui import anim, keys
from dbox.tui import app as app_mod


@pytest.fixture()
def conn(tmp_path: Path):
    connection = db_mod.connect(tmp_path)
    yield connection
    connection.close()


def _item(**over) -> dict:
    raw = {
        "id": "D01", "title": "等对方选方案", "kind": "决定", "priority": "P1", "status": "todo",
        "who": "小明", "due": None, "next": "等对方回方案", "context": "两个方案没定",
        "links": [], "history": [{"at": "2026-12-01 09:00", "by": "cli", "note": "新建"}],
        "watch": [{"type": "lark_thread", "thread": "om_fake", "label": "Lark 话题 · 方案讨论"}],
        "watch_state": {"lark_thread:om_fake": {
            "label": "Lark 话题 · 方案讨论", "fp": "fp-1", "summary": "对方给了两个方案",
            "recent": [{"time": "2026-12-01 18:20", "who": "小明", "text": "方案 A 还是 B？", "mine": False}],
        }},
    }
    raw.update(over)
    return raw


class _RecordingWin:
    """Window stand-in that keeps every string drawn into it, for asserting on
    panel content without a real curses screen."""

    def __init__(self, height: int = 20, width: int = 60) -> None:
        self.h, self.w = height, width
        self.drawn: list[str] = []

    def getmaxyx(self):
        return (self.h, self.w)

    def erase(self):
        self.drawn = []

    def addstr(self, y, x, s, attr=0):
        self.drawn.append(s)

    def text(self) -> str:
        return "\n".join(self.drawn)


def _vm(**over) -> app_mod.RowVM:
    options = over.pop("options", [])
    item = Item.from_dict(_item(**over))
    return app_mod.RowVM(item=item, tag="", tag_label="", age="1h", source="Lark 话题", options=options)


def test_options_for_prefers_generated_options_over_the_next_placeholder() -> None:
    generated = [{"title": "回复确认并关掉", "detail": "", "why": "闭环",
                  "confidence": 0.8, "recommended": True, "actions": [{"type": "status", "to": "done"}]}]
    assert app_mod.options_for(_vm(options=generated)) == generated


def test_options_for_falls_back_to_next_only_without_a_generation() -> None:
    assert app_mod.options_for(_vm(next="等对方回方案"))[0]["title"] == "等对方回方案"
    assert app_mod.options_for(_vm(next=""))[0]["title"] == "自己输入决策"


def test_build_rows_snapshots_the_generated_options(conn, tmp_path: Path) -> None:
    """Options the engine stored (label/why/actions) reach the row normalized."""
    store = Store(tmp_path)
    store.save({"version": 1, "items": [_item()], "last_refresh": None})
    assert app_mod.build_rows(store, conn)[0].options == []

    stored = [{"label": "回复确认并关掉", "why": "闭环", "actions": [{"type": "status", "to": "done"}]}]
    conn.execute("INSERT INTO generations (item_id, basis_hash, kind, options_json, created_at) VALUES (?,?,?,?,?)",
                 ("D01", "b", "suggest", json.dumps(stored, ensure_ascii=False), "2026-12-01 10:00"))
    conn.commit()
    store.load(force=True)
    assert app_mod.build_rows(store, conn)[0].options == options_mod.normalize(stored)


def test_pending_typed_decision_is_read_back_and_consumed(conn) -> None:
    opts = [{"label": "先记一笔", "actions": [{"type": "note", "text": "x"}]}]
    cur = conn.execute("INSERT INTO generations (item_id, basis_hash, kind, instruction, options_json, created_at) "
                       "VALUES (?,?,?,?,?,?)", ("D01", "b", "interpret", "记一笔", json.dumps(opts), "2026-12-01"))
    conn.commit()
    pending = db_mod.pending_interprets(conn)
    assert pending["D01"]["text"] == "记一笔" and pending["D01"]["gid"] == cur.lastrowid
    db_mod.consume_generation(conn, cur.lastrowid)
    assert db_mod.pending_interprets(conn) == {}


def test_decision_panel_shows_the_loading_line_while_generating() -> None:
    win = _RecordingWin()
    app_mod.draw_decision(win, _vm(next="等对方回方案"), 0, 0.0, generating=True)
    text = win.text()
    assert "正在生成选项" in text
    # The options it is about to replace are not offered in the meantime.
    assert "等对方回方案" not in text


def test_decision_panel_lists_the_options_when_not_generating() -> None:
    win = _RecordingWin()
    app_mod.draw_decision(win, _vm(next="等对方回方案"), 0, 0.0)
    assert "等对方回方案" in win.text()


def test_decision_panel_previews_what_the_selected_option_would_do() -> None:
    """design-v5.md:65 「选中项下方预览将要执行的内容（例如将发出的回复稿）」—
    the draft itself, not the option title echoed back."""
    generated = options_mod.normalize([{
        "label": "回复确认走这个方案，并标记完成", "why": "没有待确认项", "confidence": 0.8,
        "actions": [{"type": "reply", "text": "就按这个方案来。"}, {"type": "status", "to": "done"}],
    }])
    win = _RecordingWin()
    app_mod.draw_decision(win, _vm(options=generated), 0, 0.0)
    text = win.text()
    # 12-02 起逐个动作分行：回复是标题行 + 正文，状态是一行
    assert "将执行" in text
    assert "回复\n" in text and "就按这个方案来" in text
    assert "状态改为 done" in text


def test_decision_panel_preview_falls_back_to_the_title_without_actions() -> None:
    win = _RecordingWin()
    app_mod.draw_decision(win, _vm(next="等对方回方案"), 0, 0.0)
    assert "没有可执行的动作" in win.text()


def test_g_is_bound_to_generate_options_in_the_list_and_decision_panels() -> None:
    assert keys.handler_for("list", "g") == "generate_options"
    assert keys.handler_for("decision", "g") == "generate_options"
    assert any(k.keys == "g" and k.handler == "generate_options" for k in keys.KEYS)


def test_loop_timeout_keeps_ticking_for_a_worker_even_without_animation(monkeypatch) -> None:
    monkeypatch.setenv("DBOX_NO_ANIM", "1")
    assert app_mod.loop_timeout() == -1
    assert app_mod.loop_timeout(busy=True) == anim.PERIOD_MS


def test_confirming_a_typed_decision_retires_the_older_ones_for_that_item(conn) -> None:
    """Typed twice, confirmed the newer one: the older decision must not resurface as pending."""
    opts = [{"label": "先记一笔", "actions": [{"type": "note", "text": "x"}]}]
    ids = []
    for item_id, text in (("D01", "旧的话"), ("D02", "别的事项"), ("D01", "新的话")):
        ids.append(conn.execute("INSERT INTO generations (item_id, basis_hash, kind, instruction, options_json, created_at) "
                                "VALUES (?,?,?,?,?,?)", (item_id, "b", "interpret", text, json.dumps(opts), "2026-12-01")).lastrowid)
    conn.commit()
    assert db_mod.pending_interprets(conn)["D01"]["text"] == "新的话"
    db_mod.consume_generation(conn, ids[2])
    pending = db_mod.pending_interprets(conn)
    assert "D01" not in pending
    assert pending["D02"]["text"] == "别的事项"          # 别的事项不受影响


def test_last_exec_failure_shows_until_you_act_again():
    from types import SimpleNamespace
    from dbox.tui.app import last_exec_failure
    hist = [{"at": "2026-12-09 17:35", "by": "agent", "note": "自动更新"},
            {"at": "2026-12-09 17:49", "by": "dbox", "note": "执行失败（终端新版）：简短回 Dave：网页版发送出错：超时"},
            {"at": "2026-12-09 17:49", "by": "dbox", "note": "等对方 → 轮到我：选项没执行成功，要你处理"}]
    assert last_exec_failure(SimpleNamespace(history=hist)) == ("2026-12-09 17:49", "网页版发送出错：超时")
    hist.append({"at": "2026-12-09 18:00", "by": "kan", "note": "采纳决策（终端新版）：x"})
    assert last_exec_failure(SimpleNamespace(history=hist)) is None
    assert last_exec_failure(SimpleNamespace(history=[])) is None


# ---- 12-10/12-11：还没出好选项的事项完全隐藏，不进「轮到我」也不在「执行中」 ----

def _rows_at(store_items, conn, tmp_path: Path, now: str):
    from datetime import datetime
    store = Store(tmp_path)
    store.save({"version": 1, "items": store_items, "last_refresh": None})
    when = datetime.strptime(now, "%Y-%m-%d %H:%M").replace(tzinfo=app_mod._tz())
    return app_mod.build_rows(store, conn, now=when)


def _store_gen(conn, at: str, *, kind: str = "suggest", consumed: int = 0) -> None:
    opts = [{"label": "回复确认", "actions": [{"type": "note", "text": "x"}]}]
    conn.execute("INSERT INTO generations (item_id, basis_hash, kind, options_json, created_at, consumed) "
                 "VALUES (?,?,?,?,?,?)", ("D01", "b", kind, json.dumps(opts), at, consumed))
    conn.commit()


def test_item_without_options_is_hidden_from_every_tab(conn, tmp_path: Path) -> None:
    rows = _rows_at([_item()], conn, tmp_path, "2026-12-01 18:25")
    assert rows[0].bucket == "preparing"
    for key, _ in app_mod.TABS:
        assert app_mod.rows_for_tab(rows, key) == [], key


def test_item_shows_in_my_turn_once_options_exist(conn, tmp_path: Path) -> None:
    _store_gen(conn, "2026-12-01 18:22")
    row = _rows_at([_item()], conn, tmp_path, "2026-12-01 18:25")[0]
    assert row.bucket == "todo"


def test_used_options_do_not_count(conn, tmp_path: Path) -> None:
    _store_gen(conn, "2026-12-01 18:22", consumed=1)
    assert _rows_at([_item()], conn, tmp_path, "2026-12-01 18:25")[0].bucket == "preparing"


def test_options_older_than_the_last_run_do_not_count(conn, tmp_path: Path) -> None:
    _store_gen(conn, "2026-12-01 18:00")
    conn.execute("INSERT INTO runs (item_id, instruction, status, finished_at) VALUES ('D01','x','done','2026-12-01 18:21')")
    conn.commit()
    row = _rows_at([_item()], conn, tmp_path, "2026-12-01 18:25")[0]
    assert row.bucket == "preparing"


def test_typed_decision_awaiting_confirmation_is_not_held_back(conn, tmp_path: Path) -> None:
    _store_gen(conn, "2026-12-01 18:22", kind="interpret")
    assert _rows_at([_item()], conn, tmp_path, "2026-12-01 18:25")[0].bucket == "todo"


def test_falls_back_to_my_turn_when_options_never_come(conn, tmp_path: Path) -> None:
    # 出选项失败时不能一直藏着：从最后一次变化（18:20 对方来消息）起满 10 分钟就照旧进「轮到我」
    assert app_mod.PREPARE_GRACE_MIN == 10
    assert _rows_at([_item()], conn, tmp_path, "2026-12-01 18:29")[0].bucket == "preparing"
    assert _rows_at([_item()], conn, tmp_path, "2026-12-01 18:30")[0].bucket == "todo"


def test_hidden_items_are_not_counted_in_the_header(conn, tmp_path: Path) -> None:
    rows = _rows_at([_item(), _item(id="D02", status="waiting", watch_state={})], conn, tmp_path, "2026-12-01 18:25")
    stats = app_mod.collect_stats(rows, conn)
    assert stats.counts["running"] == 0 and stats.running == 0 and stats.counts["todo"] == 0
    assert stats.counts["all"] == 1 and stats.total == 1          # 只剩等对方的 D02


def test_pending_confirmation_shows_even_without_options(conn, tmp_path: Path) -> None:
    # 我写的决定在等确认时照常显示在「轮到我」
    rows = _rows_at([_item(pending_confirm=True)], conn, tmp_path, "2026-12-01 18:25")
    assert rows[0].bucket == "todo"


def test_precheck_is_shown_before_the_actions():
    from dbox.tui import app as app_mod
    opt = {"label": "x", "actions": [], "precheck": {"keychain": ["K1"], "paths": ["/tmp/f"]}}
    lines = app_mod._precheck_lines(opt)
    assert "claude-K1" in lines[0] and "/tmp/f" in lines[0] and "不派" in lines[1]
    assert "自动继续" in app_mod._precheck_lines(dict(opt, auto_continue=True))[1]
    assert app_mod._precheck_lines({"label": "x", "actions": []}) == []


def test_a_held_post_is_shown_in_full():
    body = "发到：私聊 甲\n第一段，说明合并的经过。\n第二段，" + "很长的说明" * 30 + "\n命令：lark-cli im +messages-send"
    rows = [t for t, _ in app_mod._action_rows([{"type": "post", "id": 8, "text": body}], 60, 8, 0)]
    joined = "".join(r.strip() for r in rows)
    assert "审后按原命令发出" in rows[0] and "dbox held 8" in rows[1] and "发到：私聊 甲" in rows[2]
    assert "很长的说明" * 30 in joined and "命令：lark-cli" in joined and not any("…" in r for r in rows)


def test_only_screen_code_marks_the_screen_outdated():
    from pathlib import Path
    root = Path(app_mod.__file__).resolve().parent
    newest_tui = max(p.stat().st_mtime for p in root.rglob("*.py"))
    assert app_mod._code_mtime() == newest_tui            # engine edits (dbox/engine) don't count


def test_a_held_post_taller_than_the_panel_can_be_scrolled_to_its_end():
    body = "发到：私聊 甲\n正文：\n" + "\n".join(f"第 {k} 行" for k in range(60)) + "\n最后一行\n命令（审过后原样执行）：lark-cli"
    generated = options_mod.normalize([{"label": "审过后发出 #8：私聊 甲", "actions": [{"type": "post", "id": 8, "text": body}]}])
    win = _RecordingWin(height=20, width=60)
    app_mod.draw_decision(win, _vm(options=generated), 0, 0.0)
    assert "最后一行" not in win.text() and "PgDn" in win.text()
    win = _RecordingWin(height=20, width=60)
    off = app_mod.draw_decision(win, _vm(options=generated), 0, 0.0, offset=10_000)
    assert off > 0 and "最后一行" in win.text() and "命令（审过后原样执行）" in win.text()


def test_moving_to_an_option_below_the_fold_brings_it_on_screen():
    raw = [{"label": f"审过后发出 #{k}：私聊 乙{k}", "actions": [{"type": "post", "id": k, "text": "发到：私聊\n正文：\n" + "一行\n" * 8}]}
           for k in range(12)]
    win = _RecordingWin(height=20, width=60)
    off = app_mod.draw_decision(win, _vm(options=options_mod.normalize(raw)), 10, 0.0, offset=-1)   # -1: follow the selection
    assert off > 0 and "● 11  审过后发出 #10" in win.text()


def test_a_held_post_keeps_its_indentation_and_entities():
    body = "发到：私聊 甲\n正文：\n  - 缩进的一条 &amp; 原样\n\n下一段"
    rows = [t for t, _ in app_mod._action_rows([{"type": "post", "id": 8, "text": body}], 60, 8, 0)]
    assert any(r.endswith("  - 缩进的一条 &amp; 原样") for r in rows)
    assert any("dbox held 8" in r for r in rows)            # where to read it all outside the screen
    i_indent = next(k for k, r in enumerate(rows) if "缩进" in r)
    i_next = next(k for k, r in enumerate(rows) if r.endswith("下一段"))
    assert i_next - i_indent == 2                            # the empty line between paragraphs stays


def test_a_cut_panel_says_how_many_rows_are_left_and_how_to_see_them():
    body = "发到：私聊 甲\n正文：\n" + "\n".join(f"第 {k} 行" for k in range(60)) + "\n最后一行"
    generated = options_mod.normalize([{"label": "审过后发出 #8：私聊 甲", "actions": [{"type": "post", "id": 8, "text": body}]}])
    win = _RecordingWin(height=20, width=60)
    app_mod.draw_decision(win, _vm(options=generated), 0, 0.0)
    last = win.drawn[-1]
    assert "还有" in last and "行没显示" in last and "PgDn" in last
    win = _RecordingWin(height=20, width=60)
    app_mod.draw_decision(win, _vm(options=generated), 0, 0.0, offset=10)
    assert "上面 10 行" in win.drawn[-1]


def test_scrolling_the_context_below_the_options_reaches_its_last_row():
    hist = [{"at": f"2026-12-01 {9 + k // 60:02d}:{k % 60:02d}", "by": "agent", "note": f"记录 {k}"} for k in range(80)]
    generated = options_mod.normalize([{"label": "短选项", "actions": []}])
    win = _RecordingWin(height=20, width=60)
    app_mod.draw_decision(win, _vm(options=generated, history=hist), 0, 0.0)
    assert "还有" in win.drawn[-1]
    win = _RecordingWin(height=20, width=60)
    app_mod.draw_decision(win, _vm(options=generated, history=hist), 0, 0.0, offset=10_000)
    assert "到底了" in win.drawn[-1]

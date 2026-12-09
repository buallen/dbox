"""决策面板真的能执行：回车执行选中项、0 关闭此项、列表数字直达决策（12-02 反馈「右边选项点了没用」）。

执行走真正的内置引擎（子进程 `python -m dbox engine execute`），配置目录指向测试自己的空目录。"""
import time

from dbox import cli
from dbox import db as db_mod
from dbox.store import Store
from dbox.tui import app as app_mod
from dbox.tui import keys


def _app(tmp_path, monkeypatch, options):
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))   # the engine subprocess reads no real config
    store = Store(tmp_path)
    store.save({"version": 1, "last_refresh": None,
                "items": [{"id": "D01", "title": "示例事项", "status": "todo", "priority": "P1", "next": "回复对方",
                           "watch": [], "watch_state": {}, "history": []}]})
    conn = db_mod.connect(tmp_path)
    app = app_mod.App(store, conn, {})
    monkeypatch.setattr(app_mod, "options_for", lambda vm: options)
    return app, store


def _settle(app, timeout=60.0):
    deadline = time.time() + timeout
    while app.busy and time.time() < deadline:
        time.sleep(0.05)
    assert not app.busy, f"engine call still running: {app.busy}"
    app.poll_background()


def test_enter_runs_selected_option(tmp_path, monkeypatch):
    opts = [{"title": "先记一笔", "actions": [{"type": "note", "text": "已看过"}]},
            {"title": "改成等对方", "actions": [{"type": "status", "to": "waiting"}]}]
    app, store = _app(tmp_path, monkeypatch, opts)
    app.choose_option(1)
    assert app.mode == "decision" and app.decision_sel == 1
    app.confirm_option()
    _settle(app)
    item = store.load(force=True)["items"][0]
    assert item["status"] == "waiting"
    assert app.mode == "list" and app.message.startswith("✓ D01 已执行")


def test_enter_on_option_without_actions_explains_instead_of_silence(tmp_path, monkeypatch):
    app, store = _app(tmp_path, monkeypatch, [{"title": "自己输入决策"}])
    app.open_decision()
    app.confirm_option()
    assert "没有可执行的动作" in app.message
    assert store.load(force=True)["items"][0]["status"] == "todo"


def test_failed_action_is_reported_on_screen(tmp_path, monkeypatch):
    opts = [{"title": "回复对方", "actions": [{"type": "reply", "text": "收到"}]}]
    app, store = _app(tmp_path, monkeypatch, opts)
    app.open_decision()
    app.confirm_option()
    _settle(app)
    assert app.message.startswith("✗ D01 没有执行")
    assert store.load(force=True)["items"][0]["status"] == "todo"


def test_zero_closes_item(tmp_path, monkeypatch):
    app, store = _app(tmp_path, monkeypatch, [])
    app.close_item()
    _settle(app)
    item = store.load(force=True)["items"][0]
    assert item["status"] == "done"
    assert any("关闭此项" in h["note"] for h in item["history"])


def test_decision_keys_are_bound():
    assert keys.handler_for("decision", "\n") == "confirm_option"
    assert keys.handler_for("decision", "0") == "close_item"
    assert keys.handler_for("decision", "j") == "decision_down"
    assert keys.handler_for("decision", "KEY_UP") == "decision_up"
    assert keys.handler_for("list", "1") == "choose_option"
    assert keys.handler_for("list", "0") == "close_item"


def _search_app(tmp_path, monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    store = Store(tmp_path)
    store.save({"version": 1, "last_refresh": None, "items": [
        {"id": "D01", "title": "确认发布范围", "status": "todo", "who": "Alice", "kind": "决定",
         "next": "回群里给结论", "context": "两个候选方案", "watch": [], "watch_state": [],
         "history": []},
        {"id": "D02", "title": "回接口问题", "status": "todo", "who": "Bob", "kind": "回复",
         "next": "写清字段含义", "context": "", "watch": [], "watch_state": [], "history": []},
    ]})
    return app_mod.App(store, db_mod.connect(tmp_path), {})


def test_search_covers_the_same_fields_as_dbox_list_search(tmp_path, monkeypatch):
    """`/` 搜索曾只比标题，于是搜「D01」这个每行都印着的编号一条都搜不到；
    `dbox list --search` 和 `/dbox search` 一直比的是编号/人/背景/下一步/类型。"""
    app = _search_app(tmp_path, monkeypatch)
    for needle, expected in (("D01", ["D01"]),       # 编号
                             ("d02", ["D02"]),       # 编号，大小写不敏感
                             ("alice", ["D01"]),     # 人
                             ("候选", ["D01"]),       # 背景
                             ("字段", ["D02"]),       # 下一步
                             ("回复", ["D02"]),       # 类型
                             ("确认发布", ["D01"]),    # 标题照旧
                             ("无此关键词", [])):
        app.search(needle)
        assert [vm.item.id for vm in app.visible_rows()] == expected, f"搜「{needle}」不对"


def test_search_text_is_the_same_field_set_as_the_cli(tmp_path, monkeypatch):
    """两份实现必须咬在同一组字段上，不然终端和 Lark 又会搜出不同结果。"""
    item = app_mod.Item.from_dict({"id": "D07", "title": "标题", "who": "Bob", "kind": "评审",
                                   "context": "背景", "next": "下一步"})
    assert app_mod.search_text(item) == cli._search_text(item.to_dict())

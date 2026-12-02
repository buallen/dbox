from pathlib import Path

from dbox import db
from dbox.agents import execute
from dbox.lark import bot, cards
from dbox.store import Store

CONFIG_BALANCED = {"policy": "balanced"}


class FakeClient:
    def __init__(self) -> None:
        self.patched: list[tuple[str, dict]] = []
        self.cards: list[tuple[str, dict, bool]] = []
        self.texts: list[tuple[str, str, bool]] = []
        self._next_reply_id = 1

    def patch_card(self, message_id, card):
        self.patched.append((message_id, card))
        return None

    def reply_card(self, message_id, card, thread=False):
        self.cards.append((message_id, card, thread))
        mid = f"reply-{self._next_reply_id}"
        self._next_reply_id += 1
        return mid, None

    def reply_text(self, message_id, text, thread=False):
        self.texts.append((message_id, text, thread))
        return None


def _store(tmp_path: Path, *, next_text: str = "跟产品确认范围") -> Store:
    store = Store(tmp_path)
    store.save({
        "version": 1,
        "items": [{"id": "D01", "title": "核对发布清单", "priority": "P1", "status": "todo", "next": next_text, "history": []}],
        "last_refresh": None,
    })
    return store


def _conn(tmp_path: Path):
    return db.connect(tmp_path)


def _with_reply_option(item_id="D01"):
    def options_for_item(_raw):
        return [{"title": "回复确认", "confidence": 1.0, "actions": [{"type": "reply", "text": "收到，马上处理"}]}]
    return options_for_item


def _with_status_option():
    def options_for_item(_raw):
        return [{"title": "标记完成", "confidence": 1.0, "actions": [{"type": "status", "to": "done"}]}]
    return options_for_item


# ---- button channel: card.action.trigger ----


def test_button_auto_action_patches_card_to_handled(tmp_path: Path) -> None:
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    bot.handle_card_action(
        {"dbox_action": "option", "item": "D01", "index": 0}, "card_1",
        client=client, conn=conn, store=store, config=CONFIG_BALANCED,
        options_for_item=_with_status_option(),
    )
    assert client.patched
    mid, card = client.patched[0]
    assert mid == "card_1"
    assert card["header"]["subtitle"]["content"] == "✓ 已处理"
    assert store.load(force=True)["items"][0]["status"] == "done"


def test_button_option_with_no_actions_explains_instead_of_asking(tmp_path: Path) -> None:
    """The fallback option (synthesized from `next`) has no `actions` —
    clicking it must not produce a confirm card for nothing to confirm."""
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    bot.handle_card_action(
        {"dbox_action": "option", "item": "D01", "index": 0}, "card_1",
        client=client, conn=conn, store=store, config=CONFIG_BALANCED,
    )
    assert not client.cards
    assert not client.patched
    assert client.texts
    assert "可执行" in client.texts[0][1]


def test_button_ask_action_sends_confirm_card_and_marks_pending(tmp_path: Path) -> None:
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    bot.handle_card_action(
        {"dbox_action": "option", "item": "D01", "index": 0}, "card_1",
        client=client, conn=conn, store=store, config={"policy": "conservative"},
        options_for_item=_with_reply_option(),
    )
    assert len(client.cards) == 1
    mid, confirm_card, thread = client.cards[0]
    assert mid == "card_1"
    assert thread is True
    row = conn.execute("SELECT * FROM lark_pending WHERE item_id='D01' AND state='open'").fetchone()
    assert row is not None
    assert row["card_mid"] == "reply-1"
    # item store is untouched until confirmed
    assert store.load(force=True)["items"][0]["status"] == "todo"


def test_button_option_out_of_range_replies_with_error(tmp_path: Path) -> None:
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    bot.handle_card_action(
        {"dbox_action": "option", "item": "D01", "index": 5}, "card_1",
        client=client, conn=conn, store=store, config=CONFIG_BALANCED,
    )
    assert "只有" in client.texts[0][1]


def test_close_button_archives_item_and_patches_card(tmp_path: Path) -> None:
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    bot.handle_card_action(
        {"dbox_action": "close", "item": "D01"}, "card_1",
        client=client, conn=conn, store=store, config=CONFIG_BALANCED,
    )
    assert store.load(force=True)["items"][0]["status"] == "archived"
    assert client.patched
    assert client.patched[0][1]["header"]["subtitle"]["content"] == "已关闭"


def test_close_button_never_asks_for_confirmation(tmp_path: Path) -> None:
    """`0 关闭此项` is the one answer that must always be free: no policy tier
    and no low-confidence generation may put a confirm card in front of it."""
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    bot.handle_card_action(
        {"dbox_action": "close", "item": "D01"}, "card_1",
        client=client, conn=conn, store=store, config={"policy": "conservative"},
    )
    assert store.load(force=True)["items"][0]["status"] == "archived"
    assert not client.cards  # no confirm card
    assert not conn.execute("SELECT 1 FROM lark_pending").fetchall()
    assert client.patched[0][1]["header"]["subtitle"]["content"] == "已关闭"


def test_snooze_button_is_always_auto_regardless_of_policy(tmp_path: Path) -> None:
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    bot.handle_card_action(
        {"dbox_action": "snooze", "item": "D01"}, "card_1",
        client=client, conn=conn, store=store, config={"policy": "conservative"},
    )
    assert store.load(force=True)["items"][0]["status"] == "snoozed"
    assert client.patched


def test_unknown_item_on_button_replies_with_error_and_does_not_crash(tmp_path: Path) -> None:
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    bot.handle_card_action(
        {"dbox_action": "close", "item": "D99"}, "card_1",
        client=client, conn=conn, store=store, config=CONFIG_BALANCED,
    )
    assert not client.patched
    assert "D99" in client.texts[0][1]


def test_more_button_lists_remaining_options(tmp_path: Path) -> None:
    def four_options(_raw):
        return [{"title": f"选项{i}", "actions": []} for i in range(4)]

    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    bot.handle_card_action(
        {"dbox_action": "more", "item": "D01"}, "card_1",
        client=client, conn=conn, store=store, config=CONFIG_BALANCED,
        options_for_item=four_options,
    )
    assert "选项3" in client.texts[0][1]
    assert str(cards.MAX_RENDERED_OPTIONS + 1) in client.texts[0][1]


def test_open_button_replies_with_the_items_card_in_the_thread(tmp_path: Path) -> None:
    from dbox.lark import commands

    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    bot.handle_card_action(
        {"dbox_action": "open", "item": "D01"}, "list_card_1",
        client=client, conn=conn, store=store, config=CONFIG_BALANCED,
    )
    mid, card, thread = client.cards[0]
    assert (mid, thread) == ("list_card_1", True)
    assert card["header"]["title"]["content"] == "P1 · D01"
    # indexed, so a number typed under the card it just sent routes to D01
    assert commands.item_of_thread(conn, "reply-1") == "D01"


def test_open_button_for_an_unknown_item_replies_with_text(tmp_path: Path) -> None:
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    bot.handle_card_action(
        {"dbox_action": "open", "item": "D99"}, "list_card_1",
        client=client, conn=conn, store=store, config=CONFIG_BALANCED,
    )
    assert not client.cards
    assert "D99" in client.texts[0][1]


def test_confirm_button_runs_the_pending_option_and_patches_card(tmp_path: Path) -> None:
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    bot.handle_card_action(
        {"dbox_action": "option", "item": "D01", "index": 0}, "card_1",
        client=client, conn=conn, store=store, config={"policy": "conservative"},
        options_for_item=_with_reply_option(),
    )
    pending_id = conn.execute("SELECT id FROM lark_pending WHERE item_id='D01'").fetchone()["id"]

    def reply_handler(action):
        return f"已发送：{action['text']}"

    bot.handle_card_action(
        {"dbox_action": "confirm", "item": "D01", "pending": pending_id}, "reply-1",
        client=client, conn=conn, store=store, config={"policy": "conservative"},
        handlers={"reply": reply_handler},
    )

    row = conn.execute("SELECT state FROM lark_pending WHERE id=?", (pending_id,)).fetchone()
    assert row["state"] == "done"
    assert store.load(force=True)["items"][0]["history"]
    assert "已发送" in store.load(force=True)["items"][0]["history"][-1]["note"]


def test_button_next_action_is_recorded_as_the_users_own_next(tmp_path: Path) -> None:
    """Tapping an option is the person's decision, so `next_by` says `user` —
    `dbox/agents/generate.py:basis()` only discounts a `next` the agent set
    by itself."""
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)

    def options_for_item(_raw):
        return [{"title": "定下一步", "confidence": 1.0,
                 "actions": [{"type": "next", "text": "按方案 A 推进"}]}]

    bot.handle_card_action(
        {"dbox_action": "option", "item": "D01", "index": 0}, "card_1",
        client=client, conn=conn, store=store, config=CONFIG_BALANCED,
        options_for_item=options_for_item,
    )

    raw = store.load(force=True)["items"][0]
    assert raw["next"] == "按方案 A 推进"
    assert raw["next_by"] == execute.ACTOR_USER


def test_confirmed_option_records_the_next_as_the_users_own(tmp_path: Path) -> None:
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)

    def options_for_item(_raw):
        return [{"title": "回复并定下一步", "confidence": 1.0, "actions": [
            {"type": "reply", "text": "收到，马上处理"},
            {"type": "next", "text": "按方案 A 推进"},
        ]}]

    bot.handle_card_action(
        {"dbox_action": "option", "item": "D01", "index": 0}, "card_1",
        client=client, conn=conn, store=store, config={"policy": "conservative"},
        options_for_item=options_for_item,
    )
    pending_id = conn.execute("SELECT id FROM lark_pending WHERE item_id='D01'").fetchone()["id"]
    assert "next_by" not in store.load(force=True)["items"][0]  # nothing ran yet

    bot.handle_card_action(
        {"dbox_action": "confirm", "item": "D01", "pending": pending_id}, "reply-1",
        client=client, conn=conn, store=store, config={"policy": "conservative"},
        handlers={"reply": lambda action: f"已发送：{action['text']}"},
    )

    raw = store.load(force=True)["items"][0]
    assert raw["next"] == "按方案 A 推进"
    assert raw["next_by"] == execute.ACTOR_USER


def test_confirm_without_a_handler_for_the_action_fails_gracefully(tmp_path: Path) -> None:
    """`reply` has no built-in handler (resolving a Lark thread target is
    watcher-layer work, out of scope here) — confirming such a pending
    option must report `failed`, not crash."""
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    bot.handle_card_action(
        {"dbox_action": "option", "item": "D01", "index": 0}, "card_1",
        client=client, conn=conn, store=store, config={"policy": "conservative"},
        options_for_item=_with_reply_option(),
    )
    pending_id = conn.execute("SELECT id FROM lark_pending WHERE item_id='D01'").fetchone()["id"]
    bot.handle_card_action(
        {"dbox_action": "confirm", "item": "D01", "pending": pending_id}, "reply-1",
        client=client, conn=conn, store=store, config={"policy": "conservative"},
    )
    row = conn.execute("SELECT state FROM lark_pending WHERE id=?", (pending_id,)).fetchone()
    assert row["state"] == "failed"
    assert "出错" in client.texts[-1][1]


def test_cancel_button_closes_pending_without_running_anything(tmp_path: Path) -> None:
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    bot.handle_card_action(
        {"dbox_action": "option", "item": "D01", "index": 0}, "card_1",
        client=client, conn=conn, store=store, config={"policy": "conservative"},
        options_for_item=_with_reply_option(),
    )
    pending_id = conn.execute("SELECT id FROM lark_pending WHERE item_id='D01'").fetchone()["id"]
    bot.handle_card_action(
        {"dbox_action": "cancel", "item": "D01", "pending": pending_id}, "reply-1",
        client=client, conn=conn, store=store, config={"policy": "conservative"},
    )
    row = conn.execute("SELECT state FROM lark_pending WHERE id=?", (pending_id,)).fetchone()
    assert row["state"] == "cancelled"
    assert not store.load(force=True)["items"][0].get("history")


def test_confirm_with_unknown_pending_id_replies_gracefully(tmp_path: Path) -> None:
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    bot.handle_card_action(
        {"dbox_action": "confirm", "item": "D01", "pending": 999}, "card_1",
        client=client, conn=conn, store=store, config=CONFIG_BALANCED,
    )
    assert "没有待确认" in client.texts[0][1]


# ---- thread-text channel ----


def test_top_level_text_falls_through_to_dbox_commands(tmp_path: Path) -> None:
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    handled = bot.handle_thread_text(client, conn, store, CONFIG_BALANCED, "om_1", None, "/dbox list")
    assert handled is True
    assert client.cards


def test_unrelated_top_level_text_is_not_handled(tmp_path: Path) -> None:
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    handled = bot.handle_thread_text(client, conn, store, CONFIG_BALANCED, "om_1", None, "随便说点什么")
    assert handled is False


def test_thread_text_digit_selects_option_same_as_button(tmp_path: Path) -> None:
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    conn.execute("INSERT INTO lark_cards (item_id, gid, message_id, sent_at) VALUES ('D01', 0, 'root_1', '2026-12-01')")
    conn.commit()
    handled = bot.handle_thread_text(
        client, conn, store, CONFIG_BALANCED, "msg_2", "root_1", "1",
        options_for_item=_with_status_option(),
    )
    assert handled is True
    assert store.load(force=True)["items"][0]["status"] == "done"
    assert client.patched and client.patched[0][0] == "root_1"


def test_thread_text_zero_closes_the_item_directly(tmp_path: Path) -> None:
    """The footer promises "回 0 关闭此项" — from the phone's reply box that is
    the only way to close, so it has to archive and repaint the card without
    a confirmation step, exactly like the button."""
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    conn.execute("INSERT INTO lark_cards (item_id, gid, message_id, sent_at) VALUES ('D01', 0, 'root_1', '2026-12-01')")
    conn.commit()
    handled = bot.handle_thread_text(
        client, conn, store, {"policy": "conservative"}, "msg_2", "root_1", "0",
        options_for_item=_with_reply_option(),
    )
    assert handled is True
    assert store.load(force=True)["items"][0]["status"] == "archived"
    assert client.patched and client.patched[0][0] == "root_1"
    assert client.patched[0][1]["header"]["subtitle"]["content"] == "已关闭"
    assert not client.cards and not client.texts  # no confirm card, no "只有 N 个"


def test_thread_text_zero_is_not_read_as_an_option_number(tmp_path: Path) -> None:
    """Regression: options are numbered from 1, so `0` used to fall into the
    digit branch as index -1 and come back as "选项只有 1 个"."""
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    conn.execute("INSERT INTO lark_cards (item_id, gid, message_id, sent_at) VALUES ('D01', 0, 'root_1', '2026-12-01')")
    conn.commit()
    bot.handle_thread_text(
        client, conn, store, CONFIG_BALANCED, "msg_2", "root_1", "0",
        options_for_item=_with_status_option(),
    )
    assert store.load(force=True)["items"][0]["status"] == "archived"  # not "done"
    assert not any("只有" in text for _, text, _ in client.texts)


def test_thread_text_for_unknown_thread_replies_with_guidance(tmp_path: Path) -> None:
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    handled = bot.handle_thread_text(client, conn, store, CONFIG_BALANCED, "msg_2", "root_unknown", "1")
    assert handled is True
    assert "/dbox" in client.texts[0][1]


def test_thread_text_confirm_runs_the_latest_pending(tmp_path: Path) -> None:
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    conn.execute("INSERT INTO lark_cards (item_id, gid, message_id, sent_at) VALUES ('D01', 0, 'root_1', '2026-12-01')")
    conn.commit()
    bot.handle_thread_text(
        client, conn, store, {"policy": "conservative"}, "msg_1", "root_1", "1",
        options_for_item=_with_reply_option(),
    )
    handled = bot.handle_thread_text(
        client, conn, store, CONFIG_BALANCED, "msg_2", "root_1", "确认",
        handlers={"reply": lambda action: f"已发送：{action['text']}"},
    )
    assert handled is True
    row = conn.execute("SELECT state FROM lark_pending WHERE item_id='D01'").fetchone()
    assert row["state"] == "done"


def test_thread_text_cancel_closes_pending(tmp_path: Path) -> None:
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    conn.execute("INSERT INTO lark_cards (item_id, gid, message_id, sent_at) VALUES ('D01', 0, 'root_1', '2026-12-01')")
    conn.commit()
    bot.handle_thread_text(
        client, conn, store, {"policy": "conservative"}, "msg_1", "root_1", "1",
        options_for_item=_with_reply_option(),
    )
    handled = bot.handle_thread_text(client, conn, store, CONFIG_BALANCED, "msg_2", "root_1", "取消")
    assert handled is True
    row = conn.execute("SELECT state FROM lark_pending WHERE item_id='D01'").fetchone()
    assert row["state"] == "cancelled"


def test_thread_text_confirm_with_no_pending_replies_gracefully(tmp_path: Path) -> None:
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    conn.execute("INSERT INTO lark_cards (item_id, gid, message_id, sent_at) VALUES ('D01', 0, 'root_1', '2026-12-01')")
    conn.commit()
    handled = bot.handle_thread_text(client, conn, store, CONFIG_BALANCED, "msg_2", "root_1", "确认")
    assert handled is True
    assert "没有待确认" in client.texts[0][1]


def test_thread_text_freeform_is_logged_as_a_note(tmp_path: Path) -> None:
    client, store, conn = FakeClient(), _store(tmp_path), _conn(tmp_path)
    conn.execute("INSERT INTO lark_cards (item_id, gid, message_id, sent_at) VALUES ('D01', 0, 'root_1', '2026-12-01')")
    conn.commit()
    handled = bot.handle_thread_text(client, conn, store, CONFIG_BALANCED, "msg_2", "root_1", "先晚点处理，明天再说")
    assert handled is True
    history = store.load(force=True)["items"][0]["history"]
    assert history
    assert "先晚点处理" in history[-1]["note"]
    assert client.patched  # note is low-risk -> auto -> card patched to handled

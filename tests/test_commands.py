from pathlib import Path

from dbox import db
from dbox.agents import generate, options as options_mod
from dbox.lark import commands
from dbox.store import Store


class FakeClient:
    def __init__(self) -> None:
        self.cards: list[tuple[str, dict]] = []
        self.texts: list[tuple[str, str]] = []

    def reply_card(self, message_id, card, thread=False):
        self.cards.append((message_id, card))
        return f"reply-{len(self.cards)}", None

    def reply_text(self, message_id, text, thread=False):
        self.texts.append((message_id, text))
        return None


def _store(tmp_path: Path) -> Store:
    store = Store(tmp_path)
    store.save({
        "version": 1,
        "items": [
            {"id": "D01", "title": "核对发布清单", "priority": "P0", "status": "todo", "next": "跟产品确认范围"},
            {"id": "D02", "title": "回复客户工单", "priority": "P1", "status": "todo", "next": ""},
            {"id": "D03", "title": "已完成的旧事项", "priority": "P2", "status": "done", "next": ""},
        ],
        "last_refresh": None,
    })
    return store


def _generate_options(conn, item_id: str) -> int:
    """One `generations` row for `item_id`, returning its gid."""
    return generate.cache_put(
        conn, item_id, "basis-1", {"summary": "对方已经回了，等你点头", "situation": ""},
        options=options_mod.normalize([{"label": "照方案走", "actions": [{"type": "note", "text": "x"}]}]),
    )


def test_list_command_returns_only_todo_items_as_a_list_card(tmp_path: Path) -> None:
    client = FakeClient()
    handled = commands.handle(client, "om_1", "/dbox list", _store(tmp_path))
    assert handled is True
    assert len(client.cards) == 1
    mid, card = client.cards[0]
    assert mid == "om_1"
    assert "2" in card["header"]["title"]["content"]  # D01 + D02, D03 is done


def _row_texts(card) -> list[str]:
    return [e["text"]["content"] for e in card["elements"] if e.get("tag") == "div"]


def test_search_command_returns_a_search_card_with_matching_items(tmp_path: Path) -> None:
    client = FakeClient()
    handled = commands.handle(client, "om_1", "/dbox search 客户", _store(tmp_path))
    assert handled is True
    mid, card = client.cards[0]
    rows = " ".join(_row_texts(card))
    assert "D02" in rows
    assert "D01" not in rows


def test_search_command_is_case_insensitive_on_the_dbox_prefix(tmp_path: Path) -> None:
    client = FakeClient()
    handled = commands.handle(client, "om_1", "/DBOX search 客户", _store(tmp_path))
    assert handled is True
    assert len(client.cards) == 1


def test_id_command_returns_that_items_card(tmp_path: Path) -> None:
    client = FakeClient()
    handled = commands.handle(client, "om_1", "/dbox D01", _store(tmp_path))
    assert handled is True
    mid, card = client.cards[0]
    assert card["header"]["title"]["content"] == "P0 · D01"


def test_list_command_groups_an_item_with_a_run_in_flight_under_running(tmp_path: Path) -> None:
    client = FakeClient()
    conn = db.connect(tmp_path)
    # Through the writer, not a literal status: a hand-written 'running' here
    # is what hid the 执行中 group being permanently empty on real data.
    db.start_run(conn, "D01", "x", started_at="2026-12-02 09:00:00")
    commands.handle(client, "om_1", "/dbox list", _store(tmp_path), conn=conn)
    mid, card = client.cards[0]
    groups = {t for t in (e.get("content", "") for e in card["elements"] if e.get("tag") == "markdown")}
    assert f"**{commands.cards.GROUP_RUNNING} · 1**" in groups
    assert f"**{commands.cards.GROUP_MINE} · 1**" in groups  # D02 only; D01 moved to 执行中


def test_id_command_card_links_jira_with_the_configured_base_url(tmp_path: Path) -> None:
    store = _store(tmp_path)
    raw = store.load()
    raw["items"][0]["watch"] = [{"type": "jira", "key": "ABC-1"}]
    store.save(raw)
    client = FakeClient()
    commands.handle(client, "om_1", "/dbox D01", store, config={"jira": {"base_url": "https://jira.example/"}})
    mid, card = client.cards[0]
    assert any("https://jira.example/browse/ABC-1" in e.get("content", "") for e in card["elements"])


def test_id_command_for_unknown_item_replies_with_text_not_a_card(tmp_path: Path) -> None:
    client = FakeClient()
    handled = commands.handle(client, "om_1", "/dbox D99", _store(tmp_path))
    assert handled is True
    assert not client.cards
    assert "D99" in client.texts[0][1]


def test_unrelated_text_is_not_handled(tmp_path: Path) -> None:
    client = FakeClient()
    handled = commands.handle(client, "om_1", "明天再看看", _store(tmp_path))
    assert handled is False
    assert not client.cards
    assert not client.texts


def test_id_command_remembers_the_sent_card_for_thread_lookup(tmp_path: Path) -> None:
    client = FakeClient()
    conn = db.connect(tmp_path)
    commands.handle(client, "om_1", "/dbox D01", _store(tmp_path), conn=conn)
    assert commands.item_of_thread(conn, "reply-1") == "D01"


def test_item_of_thread_returns_none_for_unknown_message(tmp_path: Path) -> None:
    conn = db.connect(tmp_path)
    assert commands.item_of_thread(conn, "om_never_sent") is None


def test_id_command_card_leads_with_the_agents_summary_not_the_title(tmp_path: Path) -> None:
    """A pushed card and a previewed/replied card have to say the same thing:
    the summary was read only by `push`, so the same item described itself with
    the agent's sentence in Lark and with its bare title here."""
    conn = db.connect(tmp_path)
    gid = _generate_options(conn, "D01")
    client = FakeClient()
    commands.handle(client, "om_1", "/dbox D01", _store(tmp_path), conn=conn)
    mid, card = client.cards[0]
    assert "对方已经回了，等你点头" in card["elements"][0]["content"]
    assert commands.card_source({"id": "D01", "next": "跟产品确认范围"}, conn)[2] == gid


def test_a_reply_card_without_a_generation_does_not_occupy_the_push_slot(tmp_path: Path) -> None:
    """`push` dedupes on `(item_id, gid)` and a placeholder card is `gid` 0, so
    filing a `/dbox D01` reply under 0 made D01 unpushable forever."""
    conn = db.connect(tmp_path)
    commands.handle(FakeClient(), "om_1", "/dbox D01", _store(tmp_path), conn=conn)
    rows = conn.execute("SELECT gid FROM lark_cards WHERE item_id='D01'").fetchall()
    assert [row["gid"] for row in rows] == [commands.REPLY_GID]


def test_a_reply_card_showing_a_generation_is_filed_under_that_generation(tmp_path: Path) -> None:
    """The other half of the rule: these options *were* seen, so a push of the
    same generation would be a duplicate and is meant to be skipped."""
    conn = db.connect(tmp_path)
    gid = _generate_options(conn, "D01")
    commands.handle(FakeClient(), "om_1", "/dbox D01", _store(tmp_path), conn=conn)
    rows = conn.execute("SELECT gid FROM lark_cards WHERE item_id='D01'").fetchall()
    assert [row["gid"] for row in rows] == [gid]


def test_fallback_options_synthesizes_a_single_option_from_next() -> None:
    out = commands.fallback_options({"next": "跟产品确认范围"})
    assert len(out) == 1
    assert out[0]["recommended"] is True


def test_fallback_options_falls_back_to_manual_entry_when_next_is_empty() -> None:
    out = commands.fallback_options({"next": ""})
    assert out[0]["title"] == "自己输入决策"

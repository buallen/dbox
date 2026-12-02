from dbox.models import Item, Kind, Status, Watch


def test_watch_round_trip() -> None:
    raw = {"type": "gh_pr", "repo": "acme/foo", "number": 123, "review": True}
    watch = Watch.from_dict(raw)
    assert watch.type == "gh_pr"
    assert watch.to_dict() == raw


def test_item_round_trip_preserves_unknown_fields() -> None:
    raw = {
        "id": "D01",
        "title": "测试",
        "kind": "跟进",
        "priority": "P1",
        "status": "todo",
        "who": "",
        "due": None,
        "next": "",
        "context": "",
        "links": [],
        "watch": [{"type": "jira", "key": "CB-1"}],
        "created": "2026-12-01 00:00",
        "history": [],
        "unread": False,
        "snooze_until": "2026-12-05",  # legacy extra field not in the dataclass
    }
    item = Item.from_dict(raw)
    assert item.id == "D01"
    assert item.watch[0].type == "jira"
    assert item.extra["snooze_until"] == "2026-12-05"
    assert item.to_dict() == raw


def test_item_drops_watch_entries_missing_type() -> None:
    raw = {"id": "D02", "title": "坏记录", "watch": [{"no_type": True}, {"type": "jira", "key": "CB-2"}]}
    item = Item.from_dict(raw)
    assert len(item.watch) == 1
    assert item.watch[0].type == "jira"


def test_status_values_match_legacy_labels() -> None:
    assert {s.value for s in Status} == {"todo", "waiting", "snoozed", "done", "archived"}


def test_kind_values_match_legacy_labels() -> None:
    assert {k.value for k in Kind} == {"跟进", "回复", "决定", "评审", "执行"}


def test_item_default_kind_is_follow_up() -> None:
    item = Item(id="D03", title="默认分类")
    assert item.kind == Kind.FOLLOW_UP.value == "跟进"

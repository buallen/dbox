from contextlib import closing

from dbox.db import connect
from dbox.store import Store
from dbox.tui.app import build_rows


def test_rows_sort_by_priority_then_last_update(tmp_path):
    store = Store(tmp_path)
    entries = [
        # D01 has the earliest deadline; D02 is newer than every P0.
        {"id": "D01", "priority": "P1", "changed_at": "2026-12-01 08:00", "due": "2026-12-02"},
        {"id": "D02", "priority": "P2", "changed_at": "2026-12-06 08:00"},
        {"id": "D03", "priority": "P0", "changed_at": "2026-11-30 08:00"},
        {"id": "D04", "priority": "P1", "changed_at": "2026-12-01 08:00:01", "due": "2026-12-10"},
        {"id": "D05", "priority": "P1", "created": "2026-12-03 08:00"},
        {"id": "D06", "priority": "P1"},
        {"id": "D07", "priority": "P3", "changed_at": "2026-12-07 08:00"},
        {"id": "D08", "priority": "P1", "changed_at": "2026-12-01 08:00:00"},
    ]
    # D08 ties with D01; preserve input order rather than using the ID as a tie-breaker.
    entries.reverse()
    store.save({"items": [{"title": "Sample item", **entry} for entry in entries]})

    with closing(connect(tmp_path)) as conn:
        rows = build_rows(store, conn)
    assert [row.item.id for row in rows] == [
        "D03", "D05", "D04", "D08", "D01", "D06", "D02", "D07",
    ]

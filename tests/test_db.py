from pathlib import Path

from dbox import db


def test_connect_creates_db_file(tmp_path: Path) -> None:
    conn = db.connect(tmp_path)
    conn.close()
    assert (tmp_path / "agent.db").exists()


def test_connect_creates_all_tables(tmp_path: Path) -> None:
    conn = db.connect(tmp_path)
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"runs", "generations", "interaction_events", "lark_cards", "lark_pending"} <= tables


def test_connect_is_idempotent(tmp_path: Path) -> None:
    db.connect(tmp_path).close()
    conn = db.connect(tmp_path)  # CREATE TABLE IF NOT EXISTS must not raise on re-run
    conn.close()


def test_runs_table_round_trip(tmp_path: Path) -> None:
    conn = db.connect(tmp_path)
    conn.execute(
        "INSERT INTO runs (item_id, instruction, status) VALUES (?, ?, ?)",
        ("D01", "do the thing", db.RUN_RUNNING),
    )
    conn.commit()
    row = conn.execute("SELECT item_id, status FROM runs").fetchone()
    assert row["item_id"] == "D01"
    assert row["status"] == db.RUN_RUNNING


def test_engine_runs_are_visible_to_the_tui_readers(tmp_path: Path) -> None:
    """The writer and the readers must share one vocabulary. The rows here come
    from the engine's own writers (never a literal status) because the split
    this guards against was invisible for exactly as long as the tests wrote
    `'running'` by hand while production wrote something else."""
    from _runs import finish_run, start_run
    from dbox.tui import app as app_mod

    conn = db.connect(tmp_path)
    run_id = start_run(tmp_path, "D01", "跑一下", started_at="2026-12-02 09:00")
    active = app_mod.active_run(conn)
    assert active is not None and active.id == run_id
    assert app_mod._tag_of(_item("D01"), active)[0] == "running"

    for ok, tag in ((True, "new_report"), (False, "failed")):
        rid = start_run(tmp_path, "D01", "跑一下", started_at="2026-12-02 09:00")
        finish_run(tmp_path, rid, finished_at="2026-12-02 09:01", ok=ok, report_json="{}")
        row = conn.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
        assert row["status"] not in db.RUN_IN_FLIGHT
        assert app_mod._tag_of(_item("D01"), app_mod._run_from_row(row))[0] == tag, ok
        assert bool(row["error"]) is (not ok)
    conn.close()


def _item(item_id: str):
    from dbox.models import Item

    return Item.from_dict({"id": item_id, "title": "x", "status": "todo"})


def test_generations_table_round_trip(tmp_path: Path) -> None:
    conn = db.connect(tmp_path)
    conn.execute(
        "INSERT INTO generations (item_id, basis_hash, kind, options_json, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        ("D01", "abc123", "suggest", "[]", "2026-12-01 00:00"),
    )
    conn.commit()
    row = conn.execute("SELECT kind, consumed FROM generations").fetchone()
    assert row["kind"] == "suggest"
    assert row["consumed"] == 0


def test_lark_cards_primary_key_is_item_and_gid(tmp_path: Path) -> None:
    conn = db.connect(tmp_path)
    conn.execute(
        "INSERT INTO lark_cards (item_id, gid, message_id, sent_at) VALUES (?, ?, ?, ?)",
        ("D01", 1, "om_1", "2026-12-01 00:00"),
    )
    conn.commit()
    row = conn.execute("SELECT state FROM lark_cards WHERE item_id=? AND gid=?", ("D01", 1)).fetchone()
    assert row["state"] == "open"


def test_connect_uses_wal_so_readers_are_not_blocked_by_a_writer(tmp_path: Path) -> None:
    writer = db.connect(tmp_path)
    writer.execute("BEGIN IMMEDIATE")
    writer.execute("INSERT INTO runs (item_id, instruction, status) VALUES ('D01', 'x', 'queued')")
    reader = db.connect(tmp_path)
    assert reader.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert reader.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0  # reads while the write is open
    writer.rollback()


def test_reap_dead_runs_fails_only_gone_processes_past_the_grace(tmp_path: Path) -> None:
    import os
    import subprocess
    import time

    conn = db.connect(tmp_path)
    gone = subprocess.Popen(["true"])
    gone.wait()
    old = time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() - 3600))
    fresh = time.strftime("%Y-%m-%d %H:%M", time.localtime())
    rows = [
        ("D1", "running", gone.pid, old),       # process gone, long ago -> reaped
        ("D2", "running", os.getpid(), old),    # still alive -> kept
        ("D3", "running", gone.pid, fresh),     # just started -> grace period
        ("D4", "running", None, old),           # no pid (in-process runner) -> kept
        ("D5", "done", gone.pid, old),          # already finished -> untouched
    ]
    conn.executemany("INSERT INTO runs (item_id, instruction, status, pid, started_at) VALUES (?, 'x', ?, ?, ?)", rows)
    conn.commit()

    dead = db.reap_dead_runs(conn)

    status = dict(conn.execute("SELECT item_id, status FROM runs").fetchall())
    assert status == {"D1": "failed", "D2": "running", "D3": "running", "D4": "running", "D5": "done"}
    assert len(dead) == 1
    error, finished = conn.execute("SELECT error, finished_at FROM runs WHERE item_id = 'D1'").fetchone()
    assert error == db.DEAD_RUN_REASON and finished
    assert db.reap_dead_runs(conn) == []


def test_latest_generation_skips_consumed_generations(tmp_path: Path) -> None:
    """Once one of a generation's options was carried out (a reply you already
    sent), it must not come back as "pick an action"."""
    import json

    conn = db.connect(tmp_path)
    for label, consumed in (("回复确认", 0), ("回复 Dave：已查到原因", 1)):
        conn.execute(
            "INSERT INTO generations (item_id, basis_hash, kind, options_json, created_at, consumed) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("D01", "x", db.SUGGEST_KIND, json.dumps([{"label": label}]), "2026-12-01 10:00", consumed),
        )
    conn.commit()
    assert [o["title"] for o in db.latest_generation(conn, "D01")["options"]] == ["回复确认"]
    conn.execute("UPDATE generations SET consumed=1")
    conn.commit()
    assert db.latest_generation(conn, "D01") is None

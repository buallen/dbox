"""SQLite schema for agent runs, generated option sets, interaction telemetry,
and Lark card / pending-confirmation bookkeeping.

Ported from the table definitions in the legacy `dbox_agent.py` / `dbox_lark.py`.
"""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path


def db_path(data_dir: Path | str) -> Path:
    return Path(data_dir).expanduser() / "agent.db"


def connect(data_dir: Path | str) -> sqlite3.Connection:
    path = db_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Background refreshes, agent runs and the Lark bot write this file while the
    # TUI reads it: wait for locks instead of failing, and use WAL so readers are
    # never blocked by a writer.
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError:
        pass  # another process holds a lock right now; the next connect will switch
    init_schema(conn)
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, item_id TEXT NOT NULL, instruction TEXT NOT NULL,
        prompt TEXT, status TEXT NOT NULL, pid INTEGER, model TEXT, started_at TEXT, finished_at TEXT,
        report_json TEXT, error TEXT, cost_usd REAL, budget_usd REAL, budget_exceeded INTEGER DEFAULT 0,
        log_path TEXT, consumed INTEGER DEFAULT 0, parent_run INTEGER, seen INTEGER DEFAULT 0)""")

    conn.execute("""CREATE TABLE IF NOT EXISTS generations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        item_id TEXT NOT NULL, basis_hash TEXT NOT NULL, kind TEXT NOT NULL,
        instruction TEXT, summary TEXT, situation TEXT, options_json TEXT NOT NULL,
        model TEXT, cost_usd REAL, created_at TEXT NOT NULL, consumed INTEGER DEFAULT 0)""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_gen ON generations(item_id, basis_hash, kind)")

    conn.execute("""CREATE TABLE IF NOT EXISTS interaction_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT, surface TEXT NOT NULL, item_id TEXT, item_kind TEXT,
        event TEXT NOT NULL, action_type TEXT, action_id TEXT, option_index INTEGER,
        menu_path TEXT, occurred_at TEXT NOT NULL, duration_ms INTEGER,
        result TEXT, cancel_reason TEXT, source TEXT)""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_interaction_lookup "
                 "ON interaction_events(item_kind, event, action_id, occurred_at)")

    conn.execute("""CREATE TABLE IF NOT EXISTS lark_cards (
        item_id TEXT, gid INTEGER, message_id TEXT, sent_at TEXT,
        state TEXT DEFAULT 'open', PRIMARY KEY (item_id, gid))""")

    conn.execute("""CREATE TABLE IF NOT EXISTS lark_pending (
        id INTEGER PRIMARY KEY AUTOINCREMENT, item_id TEXT, card_mid TEXT,
        options_json TEXT, origin TEXT, created_at REAL, state TEXT DEFAULT 'open')""")

    conn.commit()


# ---- runs.status ----
#
# One vocabulary, shared by the only writer (`dbox/cli.py:cmd_run`, through
# `start_run()`/`finish_run()`) and every reader (`dbox/tui/app.py:_tag_of` and
# `active_run()`, `dbox/lark/commands.py:running_ids`). The two sides used to
# disagree: the writer stored the words `dbox/agents/runner.py` reports
# ("started", then "ok"/"error"/"timeout"/"pool_exhausted") while the readers
# looked for "running"/"queued"/"done"/"failed" — so on real data the Lark
# 执行中 group and all three run-derived row tags (执行中 / 执行失败 / 新报告)
# were permanently empty. Readers must use these constants, never literals, so
# the next status that gets added can't quietly resurrect that split.
RUN_QUEUED = "queued"
RUN_RUNNING = "running"
RUN_DONE = "done"
RUN_FAILED = "failed"
#: The statuses that mean "an agent is working on this right now".
RUN_IN_FLIGHT = (RUN_QUEUED, RUN_RUNNING)

_RESULT_DONE = "ok"
_RESULT_REASONS = {
    "error": "agent 退出码非 0",
    "timeout": "超时被终止",
    "pool_exhausted": "模型池全部冷却中",
}


def run_status_of(result_status: str) -> tuple[str, str]:
    """`(runs.status, 失败原因)` for one of `runner`'s outcome words.

    Only `"ok"` becomes `RUN_DONE`; everything else — including a word this
    version has never heard of — is a failure, because a run whose outcome
    can't be read is not a report worth showing. The reason is what the detail
    pane prints as 上次失败 (`dbox/tui/app.py`), which is why the runner's own
    finer-grained word survives here instead of being flattened away.
    """
    text = str(result_status or "")
    if text == _RESULT_DONE:
        return RUN_DONE, ""
    return RUN_FAILED, _RESULT_REASONS.get(text, f"agent 返回 {text or '未知状态'}")


DEAD_RUN_REASON = "执行进程已经退出却没写回结果（多半是超时被杀或机器休眠），可以按 r 接着做"
_REAP_GRACE_S = 300


def _started_epoch(text: str | None) -> float | None:
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return time.mktime(time.strptime(str(text or ""), fmt))
        except ValueError:
            continue
    return None


def reap_dead_runs(conn: sqlite3.Connection, now: float | None = None) -> list[int]:
    """Marks in-flight runs whose process is gone as failed and returns their ids.

    An external runner that is killed by its own timeout (or by sleep) dies
    before it can write its status back, so without this the run shows as
    running forever. Only rows with a `pid` are judged, only after a grace
    period (the runner may still be starting), and only a definite "no such
    process" counts: a pid reused by someone else's process is left alone.
    """
    now = time.time() if now is None else now
    clause, params = in_flight_clause()
    rows = conn.execute(f"SELECT id, pid, started_at FROM runs WHERE {clause} AND pid IS NOT NULL", params).fetchall()
    dead = []
    for rid, pid, started in rows:
        began = _started_epoch(started)
        if began is None or now - began < _REAP_GRACE_S:
            continue
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            dead.append(int(rid))
        except (PermissionError, OverflowError, ValueError):
            continue
    if dead:
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(now))
        conn.executemany(
            f"UPDATE runs SET status = ?, finished_at = ?, error = ? WHERE id = ? AND {clause}",
            [(RUN_FAILED, stamp, DEAD_RUN_REASON, rid, *params) for rid in dead],
        )
        conn.commit()
    return dead


def in_flight_clause(column: str = "status") -> tuple[str, tuple[str, ...]]:
    """`("status IN (?,?)", RUN_IN_FLIGHT)` — the WHERE fragment and its
    parameters, so readers share the set itself rather than a copy of it."""
    return f"{column} IN ({','.join('?' * len(RUN_IN_FLIGHT))})", RUN_IN_FLIGHT


def start_run(
    conn: sqlite3.Connection, item_id: str, instruction: str, *,
    started_at: str, prompt: str | None = None, model: str | None = None,
) -> int:
    """Records a run as in flight and returns its `runs.id`."""
    cur = conn.execute(
        "INSERT INTO runs (item_id, instruction, prompt, status, model, started_at) VALUES (?, ?, ?, ?, ?, ?)",
        (str(item_id), str(instruction), prompt, RUN_RUNNING, model, started_at),
    )
    conn.commit()
    return int(cur.lastrowid)


def finish_run(
    conn: sqlite3.Connection, run_id: int, *, result_status: str, finished_at: str,
    model: str | None = None, report_json: str | None = None,
) -> str:
    """Closes a run out, translating `result_status` through `run_status_of()`.
    Returns the status actually stored."""
    status, reason = run_status_of(result_status)
    conn.execute(
        "UPDATE runs SET status=?, finished_at=?, model=?, report_json=?, error=? WHERE id=?",
        (status, finished_at, model, report_json, reason or None, int(run_id)),
    )
    conn.commit()
    return status

"""SQLite schema for agent runs, generated option sets, interaction telemetry,
and Lark card / pending-confirmation bookkeeping.

Ported from the table definitions in the legacy `dbox_agent.py` / `dbox_lark.py`.
"""
from __future__ import annotations

import os
import sqlite3
import time
from datetime import datetime, tzinfo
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
# One vocabulary, shared by the only writer (the engine, dbox/engine/agent.py:
# run_create / run_update / reap_dead_runs below) and every reader
# (`dbox/tui/app.py:_tag_of` and `active_run()`, the engine's Lark 执行中 list).
# The two sides once disagreed (the writer stored "started"/"ok" while readers
# looked for "running"/"done"), which left every run-derived row tag empty on
# real data. Readers must use these constants, never literals.
RUN_QUEUED = "queued"
RUN_RUNNING = "running"
RUN_DONE = "done"
RUN_FAILED = "failed"
#: The statuses that mean "an agent is working on this right now".
RUN_IN_FLIGHT = (RUN_QUEUED, RUN_RUNNING)

DEAD_RUN_REASON = "执行进程已经退出却没写回结果（多半是超时被杀或机器休眠），可以按 r 接着做"
_REAP_GRACE_S = 300


def _started_epoch(text: str | None, tz: tzinfo | None = None) -> float | None:
    """Epoch of a run stamp written in `tz` (the engine's [time] tz); None = this machine's zone."""
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            parsed = datetime.strptime(str(text or ""), fmt)
        except ValueError:
            continue
        return parsed.replace(tzinfo=tz).timestamp() if tz is not None else time.mktime(parsed.timetuple())
    return None


def reap_dead_runs(conn: sqlite3.Connection, now: float | None = None, tz: tzinfo | None = None) -> list[int]:
    """Marks in-flight runs whose process is gone as failed and returns their ids.

    An external runner that is killed by its own timeout (or by sleep) dies
    before it can write its status back, so without this the run shows as
    running forever. Only rows with a `pid` are judged, only after a grace
    period (the runner may still be starting), and only a definite "no such
    process" counts: a pid reused by someone else's process is left alone.
    Stamps are read and written in `tz` — the zone the engine stamped them in
    (config `[time] tz`); None = this machine's zone.
    """
    now = time.time() if now is None else now
    clause, params = in_flight_clause()
    rows = conn.execute(f"SELECT id, pid, started_at FROM runs WHERE {clause} AND pid IS NOT NULL", params).fetchall()
    dead = []
    for rid, pid, started in rows:
        began = _started_epoch(started, tz)
        if began is None or now - began < _REAP_GRACE_S:
            continue
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            dead.append(int(rid))
        except (PermissionError, OverflowError, ValueError):
            continue
    if dead:
        stamp = (datetime.fromtimestamp(now, tz) if tz is not None
                 else datetime.fromtimestamp(now)).strftime("%Y-%m-%d %H:%M")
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


# ---- generations (written by the engine: dbox/engine/agent.py cache_put) ----
#
# kind="suggest": option sets the agent proposed; kind="interpret": what the
# user typed, turned into actions and waiting for confirmation (consumed=1
# once executed or discarded). Readers here only display them.

SUGGEST_KIND = "suggest"
INTERPRET_KIND = "interpret"


def _stored_options(options_json) -> list[dict]:
    """A row's options in the normalized shape the TUI renders (`title`,
    `detail`, `why`, `actions`…); the engine stores `label`/`why`/`actions`."""
    import json

    from .agents import options as options_mod

    try:
        stored = json.loads(options_json)
    except (TypeError, ValueError):
        return []
    if not isinstance(stored, list) or not stored:
        return []
    if all(isinstance(o, dict) and o.get("title") for o in stored):
        return stored
    return options_mod.normalize([o for o in stored if isinstance(o, dict)])


def _live_posts(conn: sqlite3.Connection, options: list[dict]) -> list[dict]:
    """A held post's option shows the post as it is now in `held_posts` (its text, who it goes to, whether it
    was already sent), not the copy stored when the options were generated: a later fix to how a post is read,
    or the post being sent from Lark meanwhile, must show on a screen that reloads the same option set."""
    ids = [a.get("id") for o in options for a in o.get("actions") or []
           if isinstance(a, dict) and a.get("type") == "post" and isinstance(a.get("id"), int)]
    if not ids:
        return options
    try:
        cur = conn.execute(f"SELECT * FROM held_posts WHERE id IN ({','.join('?' * len(ids))})", ids)
        cols = [d[0] for d in cur.description]
        rows = {r["id"]: r for r in (dict(zip(cols, tuple(x))) for x in cur.fetchall())}
    except sqlite3.Error:        # no held_posts table yet (nothing was ever held): keep the stored text
        return options
    from .engine.postgate import review_text

    out = []
    for o in options:
        acts = [dict(a, text=review_text(rows[a["id"]])) if isinstance(a, dict) and a.get("type") == "post"
                and a.get("id") in rows else a for a in o.get("actions") or []]
        out.append(dict(o, actions=acts))
    return out


def latest_generation(conn: sqlite3.Connection, item_id: str, *, kind: str = SUGGEST_KIND) -> dict | None:
    """The item's most recent option set — `{"gid", "summary", "situation",
    "options", "created_at"}` — or `None` when there is none with options.
    Generations already consumed (one of their options was carried out) are
    skipped: offering them again would show an action you already took (a
    reply you sent) as if it still awaited your choice."""
    row = conn.execute(
        "SELECT id, summary, situation, options_json, created_at FROM generations "
        "WHERE item_id=? AND kind=? AND IFNULL(consumed, 0)=0 ORDER BY id DESC LIMIT 1", (item_id, kind)).fetchone()
    if row is None:
        return None
    options = _live_posts(conn, _stored_options(row["options_json"]))
    if not options:
        return None
    return {"gid": int(row["id"]), "summary": row["summary"] or "", "situation": row["situation"] or "",
            "options": options, "created_at": row["created_at"] or ""}


def pending_interprets(conn: sqlite3.Connection) -> dict[str, dict]:
    """`{item_id: {"gid", "text", "options"}}` — the newest unconfirmed typed decision per item."""
    out: dict[str, dict] = {}
    for row in conn.execute(
        "SELECT id, item_id, instruction, options_json FROM generations "
        "WHERE kind=? AND IFNULL(consumed,0)=0 ORDER BY id", (INTERPRET_KIND,),
    ):
        options = _stored_options(row["options_json"])
        if options:
            out[str(row["item_id"])] = {"gid": int(row["id"]), "text": row["instruction"] or "", "options": options}
    return out


def consume_generation(conn: sqlite3.Connection, gid: int) -> None:
    """Marks a typed decision as dealt with (executed or discarded), together with
    the older unconfirmed typed decisions for the same item — otherwise confirming
    the newest one would bring the previous one back as pending. A decision typed
    after this one (larger id) is left alone."""
    conn.execute(
        "UPDATE generations SET consumed=1 WHERE id=? OR (kind=? AND IFNULL(consumed,0)=0 AND id<? "
        "AND item_id=(SELECT item_id FROM generations WHERE id=?))",
        (int(gid), INTERPRET_KIND, int(gid), int(gid)),
    )
    conn.commit()

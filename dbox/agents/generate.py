"""Real option generation: ask the model pool what to do about one item,
keep only what's actually executable, and cache the result.

The chain is `basis()` → cache lookup → `dbox/agents/runner.py` (model from
`dbox/agents/pool.py`) → `parse_output()` → `validate()` → `is_degenerate()`
→ `dbox/agents/options.py:normalize()` → a row in the `generations` table
(`dbox/db.py`). Everything downstream — the TUI decision panel, Lark cards,
`dbox/agents/execute.py` — reads those cached normalized options, so a
generation happens once per *situation*, not once per render.

`basis()` is that situation's fingerprint, ported from legacy
`dbox_agent.py:basis()`: watcher fingerprints plus the fields the user
themselves can change. An agent-written `next` is deliberately excluded —
otherwise the agent's own output would look like new activity and re-trigger
generation forever. `execute.py` is what marks it as such, by writing
`next_by` when it applies a `next` action (`ACTOR_AGENT` when policy let it
run unattended, `ACTOR_USER` when the person picked the option).

Validation is not optional politeness: `prompts.SYSTEM`/`RESULT_SCHEMA` ask
for a shape, but a model can ignore both. An action that would fail or do
something unintended (a `reply` with nowhere to send it, a `status` to a
nonexistent state, a `due` that isn't a date) is dropped, and an option left
with no executable action is dropped with it — so `execute.py` never sees a
half-valid proposal. Prompt and validator share `prompts.ACTION_TYPES` as
the single list of action types.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ..models import Status, WatchType
from . import options as options_mod
from . import prompts as prompts_mod
from . import runner as runner_mod
from .pool import PoolManager

_TZ = timezone(timedelta(hours=8))

# `generations.kind`: a proactive "here's what you could do" generation, as
# opposed to legacy `interpret` (turning a typed instruction into actions).
KIND = "suggest"

DEFAULT_TIMEOUT = 180.0
DEFAULT_POOL = "claude"
# How many option candidates to look at before validation; `normalize()`
# caps the surviving ones at `prompts.MAX_OPTIONS`.
MAX_CANDIDATES = 5
SUMMARY_LIMIT = 400
SITUATION_LIMIT = 200

# Watch types that give a `reply` action somewhere to go. Anything else
# (Jira, PR, Lark task) is read-only as far as this package is concerned,
# so an option proposing a reply on those items is invalid, not just unlucky.
REPLY_WATCH_TYPES = (WatchType.LARK_THREAD.value, WatchType.LARK_CHAT.value, WatchType.MAIL_THREAD.value)

_DUE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_JUNK_RE = re.compile(r"^(test|测试|todo|tbd|n/?a|placeholder|-+|\.*)$", re.IGNORECASE)
_STATUS_VALUES = {s.value for s in Status}
_PRIORITIES = ("P0", "P1", "P2")
_PRI_ORDER = {"P0": 0, "P1": 1, "P2": 2}


def _now() -> str:
    return datetime.now(_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return datetime.now(_TZ).strftime("%Y-%m-%d")


# ---- situation fingerprint ----


def basis(raw_item: dict[str, Any]) -> str:
    """The item's situation fingerprint: new options are worth generating only
    when something outside the agent changed. Ported from legacy `basis()`."""
    states = raw_item.get("watch_state") or {}
    fps = sorted(f"{key}={(state or {}).get('fp')}" for key, state in states.items() if isinstance(state, dict))
    human_history = sum(1 for h in (raw_item.get("history") or [])
                        if isinstance(h, dict) and h.get("by") not in ("agent",))
    nxt = "" if raw_item.get("next_by") == "agent" else str(raw_item.get("next") or "")
    return "|".join(fps + [str(raw_item.get("priority") or ""), str(raw_item.get("due")),
                           nxt, str(human_history)])


def basis_hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def reply_target(raw_item: dict[str, Any]) -> tuple[bool, str]:
    """`(can_reply, label)` — whether this item has a conversation a `reply`
    action could be sent to, and what to call it in the prompt."""
    for watch in raw_item.get("watch") or []:
        if not isinstance(watch, dict) or watch.get("type") not in REPLY_WATCH_TYPES:
            continue
        label = watch.get("label") or watch.get("name") or watch.get("thread") or watch.get("chat") or ""
        return True, str(label) or str(watch.get("type"))
    return False, ""


# ---- model output → options ----


def _load_json(text: str) -> Any:
    """`json.loads`, falling back to the first JSON value embedded in a longer
    string (a CLI that prefixes its JSON with a log line, say)."""
    try:
        return json.loads(text)
    except ValueError:
        pass
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char in "{[":
            try:
                return decoder.raw_decode(text, index)[0]
            except ValueError:
                continue
    return None


def parse_output(stdout: str | None) -> tuple[dict[str, Any] | None, str | None]:
    """`(result, error)` from the agent's stdout.

    Accepts the Claude CLI's `--output-format json` envelope (the result is
    in `structured_output`, cost in `total_cost_usd`), an envelope whose
    `result` string is itself the JSON, a bare result object, and a bare
    options array — any agent command that can print one of those works as
    a backend, which is also how the tests stand in for the real CLI.
    """
    text = (stdout or "").strip()
    if not text:
        return None, "agent 没有任何输出"

    data = _load_json(text)
    if isinstance(data, list):
        return {"options": data}, None
    if not isinstance(data, dict):
        return None, f"agent 的输出不是 JSON：{text[:120]}"
    if data.get("is_error"):
        return None, str(data.get("result") or "agent 报错但没说原因")[:200]

    if "structured_output" in data:
        structured = data.get("structured_output")
        if not isinstance(structured, dict):
            return None, "agent 没有返回结构化结果"
        return dict(structured, _cost=data.get("total_cost_usd")), None
    if isinstance(data.get("options"), list):
        return dict(data, _cost=data.get("total_cost_usd")), None

    inner = _load_json(str(data.get("result") or "").strip())
    if isinstance(inner, list):
        return {"options": inner, "_cost": data.get("total_cost_usd")}, None
    if isinstance(inner, dict) and isinstance(inner.get("options"), list):
        return dict(inner, _cost=data.get("total_cost_usd")), None
    return None, "agent 的输出里没有 options"


def _clean_action(action: Any, *, can_reply: bool) -> dict[str, Any] | None:
    """One action, validated against what `dbox/agents/execute.py` can
    actually carry out. Returns `None` for anything it couldn't."""
    if not isinstance(action, dict):
        return None
    atype = action.get("type")
    if atype not in prompts_mod.ACTION_TYPES:
        return None
    text = str(action.get("text") or "").strip()
    to = str(action.get("to") or "").strip()

    if atype == "reply" and (not text or not can_reply):
        return None
    if atype in ("note", "next", "run", "snooze") and not text:
        return None
    if atype == "status" and to not in _STATUS_VALUES:
        return None
    if atype == "priority" and to not in _PRIORITIES:
        return None
    if atype == "due" and not _DUE_RE.fullmatch(text):
        return None
    return {"type": atype, "text": text, "to": to}


def validate(result: Any, *, can_reply: bool) -> dict[str, Any] | None:
    """Keeps only executable options. Returns `None` when nothing survives —
    the caller treats that as a failed generation and retries next round
    rather than caching an unusable option set. Ported from legacy
    `dbox_agent.py:validate()`."""
    if not isinstance(result, dict) or not isinstance(result.get("options"), list):
        return None

    clean: list[dict[str, Any]] = []
    for raw in result["options"][:MAX_CANDIDATES]:
        if not isinstance(raw, dict):
            continue
        label = str(raw.get("label") or raw.get("title") or "").strip()
        if not label:
            continue
        actions = [a for a in (_clean_action(x, can_reply=can_reply) for x in raw.get("actions") or []) if a]
        if not actions:
            continue
        clean.append({
            "label": label[:80],
            "why": str(raw.get("why") or "").strip()[:140],
            "confidence": raw.get("confidence", 1.0),
            "actions": actions,
        })
    if not clean:
        return None
    return {
        "summary": str(result.get("summary") or "").strip()[:SUMMARY_LIMIT],
        "situation": str(result.get("situation") or "").strip()[:SITUATION_LIMIT],
        "options": clean,
        "cost": result.get("_cost"),
    }


def is_degenerate(result: Any) -> bool:
    """Occasional model misfire: the fields all come back as `test`, `TBD`,
    `-`. Better treated as a failure to retry than cached as this item's
    considered opinion.

    Narrower than legacy `degenerate()` in two places, both deliberate: that
    version also rejected an option set whose labels were all under 8
    characters (this package clips labels to 24 display columns, so a terse
    real label is normal), and counted an *empty* summary/situation as
    evidence (they're optional in `prompts.RESULT_SCHEMA`, so missing is not
    the same as nonsense).
    """
    if not isinstance(result, dict):
        return True
    labels = [str(o.get("label") or o.get("title") or "").strip()
              for o in result.get("options") or [] if isinstance(o, dict)]
    if labels and all(len(x) < 4 or _JUNK_RE.fullmatch(x) for x in labels):
        return True
    filled = [t for t in (str(result.get(key) or "").strip() for key in ("summary", "situation")) if t]
    return bool(filled) and all(_JUNK_RE.fullmatch(t) for t in filled)


# ---- generations cache ----


def _stored_options(options_json: Any) -> list[dict[str, Any]]:
    """The options in a `generations` row, in the normalized shape every
    reader (TUI, Lark card, `dbox think`) renders.

    Rows this module writes are normalized already. A row carried over from
    the legacy `agent.db` (`scripts/migrate_legacy.py` copies it) holds the
    raw `label`/`why`/`actions` shape instead, so it goes through
    `options.normalize()` on the way out — otherwise a reader asking for
    `title` would come up empty on exactly the items with the most history.
    """
    try:
        stored = json.loads(options_json)
    except (TypeError, ValueError):
        return []
    if not isinstance(stored, list) or not stored:
        return []
    if all(isinstance(o, dict) and o.get("title") for o in stored):
        return stored
    return options_mod.normalize([o for o in stored if isinstance(o, dict)])


def cache_get(conn: sqlite3.Connection, item_id: str, bhash: str, *, kind: str = KIND) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, summary, situation, options_json, model FROM generations "
        "WHERE item_id=? AND basis_hash=? AND kind=? ORDER BY id DESC LIMIT 1",
        (item_id, bhash, kind),
    ).fetchone()
    if row is None:
        return None
    options = _stored_options(row["options_json"])
    if not options:
        return None
    return {"gid": row["id"], "summary": row["summary"] or "", "situation": row["situation"] or "",
            "options": options, "model": row["model"]}


def cache_put(
    conn: sqlite3.Connection, item_id: str, bhash: str, result: dict[str, Any],
    *, options: list[dict[str, Any]], kind: str = KIND, model: str | None = None, now: str | None = None,
) -> int:
    """Writes one generation row. `options` is the *normalized* list, so every
    reader (TUI, Lark, execute) gets the same already-capped, already-clipped
    options without re-deriving them."""
    cur = conn.execute(
        "INSERT INTO generations (item_id, basis_hash, kind, instruction, summary, situation, "
        "options_json, model, cost_usd, created_at) VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?, ?)",
        (item_id, bhash, kind, result.get("summary") or "", result.get("situation") or "",
         json.dumps(options, ensure_ascii=False), model, result.get("cost"), now or _now()),
    )
    conn.commit()
    return int(cur.lastrowid)


def latest(conn: sqlite3.Connection, item_id: str, *, kind: str = KIND) -> dict[str, Any] | None:
    """This item's most recent generation — `{"gid", "summary", "situation",
    "options"}` — regardless of whether the situation has moved on since.
    `None` when nothing has been generated yet (or the row holds no usable
    options), which is every caller's cue to fall back to its own placeholder.

    `gid` is what `dbox/lark/push.py` dedupes pushed cards on: a newer
    generation means the options on the item have changed and are worth a new
    card, the same `gid` means the reader has already seen these.
    """
    row = conn.execute(
        "SELECT id, summary, situation, options_json, created_at FROM generations "
        "WHERE item_id=? AND kind=? ORDER BY id DESC LIMIT 1",
        (item_id, kind),
    ).fetchone()
    if row is None:
        return None
    options = _stored_options(row["options_json"])
    if not options:
        return None
    return {"gid": int(row["id"]), "summary": row["summary"] or "",
            "situation": row["situation"] or "", "options": options,
            "created_at": row["created_at"] or ""}


#: Rows holding what the user typed (`i`) turned into actions, waiting for
#: their confirmation; shared with the legacy agent.db (`consumed=1` once
#: executed or discarded), so a pending decision shows up in every front end.
INTERPRET_KIND = "interpret"


def pending_interprets(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """`{item_id: {"gid", "text", "options"}}` — the newest unconfirmed typed
    decision per item."""
    out: dict[str, dict[str, Any]] = {}
    for row in conn.execute(
        "SELECT id, item_id, instruction, options_json FROM generations "
        "WHERE kind=? AND IFNULL(consumed,0)=0 ORDER BY id", (INTERPRET_KIND,),
    ):
        options = _stored_options(row["options_json"])
        if options:
            out[str(row["item_id"])] = {"gid": int(row["id"]), "text": row["instruction"] or "",
                                        "options": options}
    return out


def consume(conn: sqlite3.Connection, gid: int) -> None:
    """Marks a typed decision as dealt with (executed or discarded)."""
    conn.execute("UPDATE generations SET consumed=1 WHERE id=?", (int(gid),))
    conn.commit()


def latest_options(conn: sqlite3.Connection, item_id: str, *, kind: str = KIND) -> list[dict[str, Any]]:
    """Just the options of `latest()`; `[]` when there is no generation yet."""
    found = latest(conn, item_id, kind=kind)
    return found["options"] if found else []


# ---- generation ----


def _argv(cli: str, model: str) -> list[str]:
    """The agent command line. `--tools ''` plus `--safe-mode`/
    `--strict-mcp-config` keep this a pure "answer in JSON" call: option
    generation reads the context it was given and nothing else."""
    return [
        cli, "--print", "--model", model,
        "--output-format", "json",
        "--json-schema", json.dumps(prompts_mod.RESULT_SCHEMA, ensure_ascii=False),
        "--system-prompt", prompts_mod.SYSTEM,
        "--tools", "",
        "--safe-mode", "--strict-mcp-config",
    ]


def _failed(item_id: str, error: str, *, status: str = "error") -> dict[str, Any]:
    return {"item_id": item_id, "status": status, "options": [], "summary": "", "situation": "",
            "gid": None, "model": None, "error": error}


def generate(
    conn: sqlite3.Connection,
    raw_item: dict[str, Any],
    *,
    data_dir: Path | str,
    config: dict[str, Any] | None = None,
    pool_manager: PoolManager | None = None,
    force: bool = False,
    timeout: float | None = None,
) -> dict[str, Any]:
    """Generates (or re-uses) decision options for one item.

    Returns `{"item_id", "status", "options", "summary", "situation", "gid",
    "model", "error"}` where `status` is:

    - `"cached"` — this exact situation already has options (skipped unless `force`)
    - `"ok"` — a fresh generation was validated and written to `generations`
    - `"pool_exhausted"` — every model in the pool is cooling down; nothing ran
    - `"error"` — the agent failed, or returned nothing usable (`error` says which)

    Nothing is written to the store here: generating options is read-only
    with respect to the items file. Acting on one is `execute.py`'s job.
    """
    config = config or {}
    item_id = str(raw_item.get("id") or "")
    bhash = basis_hash(basis(raw_item))

    if not force:
        cached = cache_get(conn, item_id, bhash)
        if cached is not None:
            return {"item_id": item_id, "status": "cached", "error": None, **cached}

    agent_cfg = config.get("agent", {}) or {}
    pool_name = str(agent_cfg.get("pool") or DEFAULT_POOL)
    limit = float(timeout if timeout is not None else agent_cfg.get("timeout", DEFAULT_TIMEOUT))
    cli = str((config.get("claude", {}) or {}).get("cli", "claude"))
    can_reply, reply_label = reply_target(raw_item)
    prompt = prompts_mod.build_prompt(context=prompts_mod.render_item(
        raw_item, today=_today(), can_reply=can_reply, reply_label=reply_label))

    result = runner_mod.run_with_pool(
        lambda model: _argv(cli, model),
        pool_manager=pool_manager or PoolManager(config),
        pool_name=pool_name,
        run_id=f"think-{item_id}-{bhash}",
        data_dir=data_dir,
        prompt=prompt,
        timeout=limit,
    )

    if result["status"] == "pool_exhausted":
        return _failed(item_id, f"模型池 {pool_name} 全部在冷却中", status="pool_exhausted")
    if result["status"] == "timeout":
        return _failed(item_id, f"agent 超时（{int(limit)} 秒）")
    if result["status"] != "ok":
        tail = " ".join(str(result.get("stdout") or "").strip().splitlines()[-1:])
        return _failed(item_id, f"agent 退出码 {result.get('returncode')}：{tail[:160]}".strip())

    parsed, error = parse_output(result.get("stdout"))
    if error is not None:
        return _failed(item_id, error)
    if is_degenerate(parsed):
        return _failed(item_id, "agent 这次返回的是占位内容（test 之类），已丢弃，下一轮会重试")
    validated = validate(parsed, can_reply=can_reply)
    if validated is None:
        return _failed(item_id, "agent 给的选项都不可执行，已丢弃")

    options = options_mod.normalize(validated["options"])
    gid = cache_put(conn, item_id, bhash, validated, options=options, model=result.get("model"))
    return {"item_id": item_id, "status": "ok", "options": options, "summary": validated["summary"],
            "situation": validated["situation"], "gid": gid, "model": result.get("model"), "error": None}


def is_mine_to_move(raw_item: dict[str, Any]) -> bool:
    """Whether this item is waiting on *me* right now: not finished, and
    either mine to move (`todo`) or carrying unread external activity.
    Shared with `dbox/agents/autopilot.py`, which picks the same set of items
    to act on as `dbox think --all` picks to generate options for."""
    status = str(raw_item.get("status") or Status.TODO.value)
    if status in (Status.DONE.value, Status.ARCHIVED.value):
        return False
    return status == Status.TODO.value or bool(raw_item.get("unread"))


def needs_options(conn: sqlite3.Connection, raw_item: dict[str, Any], *, ignore_cache: bool = False) -> bool:
    """Whether `dbox think --all` should spend a model call on this item: it's
    `is_mine_to_move()` and its current situation has no options yet."""
    if not is_mine_to_move(raw_item):
        return False
    if ignore_cache:
        return True
    return cache_get(conn, str(raw_item.get("id") or ""), basis_hash(basis(raw_item))) is None


def pending_items(
    conn: sqlite3.Connection, items: list[dict[str, Any]], *,
    limit: int | None = None, ignore_cache: bool = False,
) -> list[dict[str, Any]]:
    """`needs_options()` items, most urgent first (priority, then due date)."""
    hits = [raw for raw in items if isinstance(raw, dict) and needs_options(conn, raw, ignore_cache=ignore_cache)]
    hits.sort(key=lambda raw: (_PRI_ORDER.get(raw.get("priority"), 9),
                               str(raw.get("due") or "9999-99-99"), str(raw.get("id") or "")))
    return hits[:limit] if limit is not None else hits


def generate_all(
    conn: sqlite3.Connection,
    items: list[dict[str, Any]],
    *,
    data_dir: Path | str,
    config: dict[str, Any] | None = None,
    limit: int | None = 10,
    force: bool = False,
    pool_manager: PoolManager | None = None,
) -> list[dict[str, Any]]:
    """`generate()` over the items that need it, one at a time (one shared
    `PoolManager` so a model that cools down mid-batch is skipped for the
    rest of it). Stops early on `pool_exhausted`: with every model cooling
    down the remaining items would only collect identical failures, and
    they stay pending for the next round."""
    pool_manager = pool_manager or PoolManager(config or {})
    results: list[dict[str, Any]] = []
    for raw in pending_items(conn, items, limit=limit, ignore_cache=force):
        result = generate(conn, raw, data_dir=data_dir, config=config, force=force, pool_manager=pool_manager)
        results.append(result)
        if result["status"] == "pool_exhausted":
            break
    return results

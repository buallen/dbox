"""External execution engine bridge (`[engine] cmd` in config.toml).

When configured, the TUI does not write items.json / agent.db for user actions
itself; it calls the engine instead, so an existing backend (its own Lark
sender, agent runner, history notes) stays the single writer of record.
The one exception is `runs.seen` (set when a report is opened): a local
"I've looked at it" mark for the 新报告 tag, not a business action.

Protocol — one process per call:

    <cmd...> <verb>          stdin: JSON payload      stdout: JSON reply

Verbs and payloads:

    execute    {"item_id", "option": {"label", "actions": [...]}, "origin"}
    suggest    {"item_id"}                       (writes a new option set)
    interpret  {"item_id", "text"}               -> reply has "options"
    refresh    {"item_id"?}                      (may return before it ends)
    add        {"title"}                         -> message names the new id
    autopilot  {} query / {"on": bool, "level"?} -> "on", "since", "level",
                                                    and on switching off a
                                                    "summary" (list of lines)
                                                    of what the agent did
               "level": "safe" (default, b: tidy up only) or "full" (B: also
               pick and run options on the user's behalf). Switching on with
               the other level while on changes level. An engine without
               levels may ignore it and omit "level" from the reply.

Every reply is `{"ok": bool, "message": str, ...}`. Only the last non-empty
stdout line is parsed, so an engine may print progress lines before it.
"""
from __future__ import annotations

import json
import shlex
import subprocess
from typing import Any

VERBS = ("execute", "suggest", "interpret", "refresh", "add", "autopilot")


class EngineError(RuntimeError):
    pass


def enabled(cfg: dict[str, Any] | None) -> bool:
    return bool(((cfg or {}).get("engine") or {}).get("cmd"))


def call(cfg: dict[str, Any], verb: str, payload: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
    """Runs one engine verb and returns its reply. Raises `EngineError` when the
    engine is missing, times out, exits non-zero without a reply, or answers
    something that isn't a JSON object — never returns a half-parsed reply."""
    if verb not in VERBS:
        raise EngineError(f"unknown engine verb: {verb}")
    engine_cfg = (cfg or {}).get("engine") or {}
    cmd = str(engine_cfg.get("cmd") or "").strip()
    if not cmd:
        raise EngineError("没有配置执行引擎（[engine] cmd）")
    limit = timeout if timeout is not None else float(engine_cfg.get("timeout") or 600)
    try:
        proc = subprocess.run(
            [*shlex.split(cmd), verb], input=json.dumps(payload, ensure_ascii=False),
            capture_output=True, text=True, timeout=limit,
        )
    except FileNotFoundError as exc:
        raise EngineError(f"执行引擎不存在：{exc.filename}") from exc
    except subprocess.TimeoutExpired as exc:
        raise EngineError(f"执行引擎 {int(limit)} 秒没有返回") from exc
    lines = [ln for ln in (proc.stdout or "").splitlines() if ln.strip()]
    reply: Any = None
    if lines:
        try:
            reply = json.loads(lines[-1])
        except json.JSONDecodeError:
            reply = None
    if not isinstance(reply, dict):
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-1:] or [f"退出码 {proc.returncode}"]
        raise EngineError(f"执行引擎没有给出结果：{tail[0][:200]}")
    reply.setdefault("ok", proc.returncode == 0)
    reply.setdefault("message", "")
    return reply

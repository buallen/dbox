"""分配给你的 Lark 任务 watcher — `lark-cli` path comes from config `lark.cli`;
ported from legacy `check_lark_task()`."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from .. import config as config_mod
from ..models import Watch
from . import base


def key(watch: Watch) -> str:
    return watch.extra.get("guid", "")


def _json_tip(out: str | None) -> dict[str, Any] | None:
    i = (out or "").find("{")
    if i < 0:
        return None
    try:
        return json.loads(out[i:])
    except ValueError:
        return None


def fetch(watch: Watch, config: dict[str, Any]) -> base.WatchState:
    guid = watch.extra.get("guid", "")
    cli = (config.get("lark") or {}).get("cli", "lark-cli")
    out, err = base.run_command(
        [cli, "task", "tasks", "get", "--params", json.dumps({"task_guid": guid}), "--as", "user"]
    )
    if err:
        return base.WatchState(error=err)
    data = _json_tip(out)
    task = ((data or {}).get("data") or {}).get("task") if data else None
    if not task:
        return base.WatchState(error="取不到 Lark 任务")
    done = (task.get("completed_at") or "0") not in ("0", "", None)
    due = (task.get("due") or {}).get("timestamp") or "0"
    due_s = ""
    if due not in ("0", "", None):
        due_s = datetime.fromtimestamp(int(due) / 1000, config_mod.tzinfo(config)).strftime("%m-%d")
    summary_text = base.clean_text(task.get("summary"))[:60]
    summary = ("已完成" if done else "未完成") + (f"，截止 {due_s}" if due_s else "") + (f"：{summary_text}" if summary_text else "")
    return base.WatchState(
        summary=summary, closed_hint=done, fingerprint=f"{task.get('completed_at')}|{due}|{summary_text}"
    )


base.register("lark_task", key=key, fetch=fetch)

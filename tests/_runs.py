"""Writes `runs` rows through the engine's own writers (dbox/engine/agent.py),
so TUI tests read exactly what a real run leaves behind."""
from __future__ import annotations

import copy
from pathlib import Path

from dbox import config as config_mod
from dbox.engine import agent, conf


def _engine_at(data_dir: Path | str) -> None:
    if not conf._configured or conf.S.box != str(Path(data_dir).expanduser()):
        conf.configure(copy.deepcopy(config_mod.DEFAULTS), data_dir)


def start_run(data_dir: Path | str, item_id: str, instruction: str, *, started_at: str) -> int:
    """A run the engine has launched and is now working on."""
    _engine_at(data_dir)
    rid = agent.run_create(item_id, instruction, "", started_at)
    agent.run_update(rid, status="running")
    return rid


def finish_run(data_dir: Path | str, rid: int, *, finished_at: str, ok: bool = True,
               report_json: str | None = None, error: str | None = None) -> None:
    """Closes a run the way the engine does: `done` with a report, or `failed` with a reason."""
    _engine_at(data_dir)
    agent.run_update(rid, status="done" if ok else "failed", finished_at=finished_at,
                     report_json=report_json, error=None if ok else (error or "agent 退出码非 0"))

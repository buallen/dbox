"""Agent subprocess execution.

Replaces the legacy `perl -e 'alarm N; exec @ARGV'` timeout wrapper with
`subprocess.Popen(..., start_new_session=True)` + an explicit process-group
kill on timeout, so a hung agent and any children it spawned are reliably
cleaned up without depending on perl. Each run's lifecycle is appended as
JSON lines to `<data_dir>/runs/<run_id>.jsonl`.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Sequence

from .pool import PoolManager


def log_path(data_dir: Path | str, run_id: int | str) -> Path:
    path = Path(data_dir).expanduser() / "runs" / f"{run_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _append_log(path: Path, event: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


def run(
    argv: Sequence[str],
    *,
    run_id: int | str,
    data_dir: Path | str,
    prompt: str | None = None,
    timeout: float = 600,
    model: str | None = None,
) -> dict[str, Any]:
    """Runs `argv` as a subprocess in its own session so a timeout kill takes
    the whole process group with it. Returns a result dict with at least
    `run_id`/`status`/`model`; `status` is one of "ok", "error", "timeout"."""
    path = log_path(data_dir, run_id)
    started_at = time.time()
    _append_log(path, {"event": "started", "run_id": run_id, "model": model, "argv": list(argv), "at": started_at})

    proc = subprocess.Popen(
        list(argv),
        stdin=subprocess.PIPE if prompt is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    timed_out = False
    try:
        stdout, _ = proc.communicate(prompt, timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        stdout, _ = proc.communicate()

    finished_at = time.time()
    if timed_out:
        status = "timeout"
    elif proc.returncode == 0:
        status = "ok"
    else:
        status = "error"

    result: dict[str, Any] = {
        "run_id": run_id,
        "status": status,
        "model": model,
        "returncode": proc.returncode,
        "stdout": stdout,
        "duration_s": finished_at - started_at,
    }
    _append_log(path, {"event": "finished", "run_id": run_id, "status": status,
                        "returncode": proc.returncode, "at": finished_at})
    return result


def run_with_pool(
    argv_builder: Callable[[str], Sequence[str]],
    *,
    pool_manager: PoolManager,
    pool_name: str,
    run_id: int | str,
    data_dir: Path | str,
    prompt: str | None = None,
    timeout: float = 600,
) -> dict[str, Any]:
    """Picks a model from `pool_name` via `pool_manager`, then runs
    `argv_builder(model)`. If the pool (and, per `cross_pool_fallback`, its
    sibling) is fully cooled down, returns `status="pool_exhausted"` without
    spawning a subprocess — pools never silently substitute for each other."""
    result: dict[str, Any] | None = None
    while True:
        picked = pool_manager.pick(pool_name)
        if picked.get("error") == "pool_exhausted":
            _append_log(log_path(data_dir, run_id),
                        {"event": "pool_exhausted", "run_id": run_id, "pool": pool_name, "at": time.time()})
            if result is not None:
                return result          # every model refused: report the last real failure
            return {"run_id": run_id, "status": "pool_exhausted", "model": None, "pool": pool_name}

        model = picked["model"]
        argv = argv_builder(model)
        result = run(argv, run_id=run_id, data_dir=data_dir, prompt=prompt, timeout=timeout, model=model)
        result["pool"] = picked["pool"]
        if result.get("status") == "ok" or not is_capacity_error(result):
            return result
        # 满载/限流/额度：这个模型冷却，按池里的顺序换下一个（12-02：gpt-6.2-sol at capacity 直接判失败）
        pool_manager.mark_cooldown(picked["pool"], model)
        _append_log(log_path(data_dir, run_id),
                    {"event": "model_cooldown", "run_id": run_id, "model": model, "at": time.time()})


_CAPACITY_SIGNS = ("at capacity", "rate limit", "rate_limit", "too many requests", "429", "overloaded",
                   "usage limit", "quota", "try a different model", "temporarily unavailable")


def is_capacity_error(result: dict[str, Any]) -> bool:
    """A failure that says "this model, not your request": worth trying the next model."""
    text = str(result.get("stdout") or "").lower() + str(result.get("stderr") or "").lower()
    return any(sign in text for sign in _CAPACITY_SIGNS)

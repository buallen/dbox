import json
import sys
from pathlib import Path

from dbox.agents import runner
from dbox.agents.pool import PoolManager


def _events(data_dir: Path, run_id) -> list[dict]:
    path = runner.log_path(data_dir, run_id)
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_successful_run_logs_started_and_finished(tmp_path: Path) -> None:
    result = runner.run([sys.executable, "-c", "print('hi')"], run_id="r1", data_dir=tmp_path, model="m1")
    assert result["status"] == "ok"
    assert result["returncode"] == 0
    assert "hi" in result["stdout"]

    events = _events(tmp_path, "r1")
    assert [e["event"] for e in events] == ["started", "finished"]
    assert events[1]["status"] == "ok"


def test_nonzero_exit_is_error(tmp_path: Path) -> None:
    result = runner.run([sys.executable, "-c", "import sys; sys.exit(3)"], run_id="r2", data_dir=tmp_path)
    assert result["status"] == "error"
    assert result["returncode"] == 3


def test_timeout_kills_process_group(tmp_path: Path) -> None:
    result = runner.run(
        [sys.executable, "-c", "import time; time.sleep(5)"],
        run_id="r3", data_dir=tmp_path, timeout=0.3,
    )
    assert result["status"] == "timeout"
    events = _events(tmp_path, "r3")
    assert events[-1]["event"] == "finished"
    assert events[-1]["status"] == "timeout"


def test_run_with_pool_exhausted_never_spawns_subprocess(tmp_path: Path) -> None:
    mgr = PoolManager({"models": {"claude": {"order": []}, "gpt": {"order": []}, "cross_pool_fallback": False}})
    called = []

    def argv_builder(model: str) -> list[str]:
        called.append(model)
        return [sys.executable, "-c", "print('should not run')"]

    result = runner.run_with_pool(
        argv_builder, pool_manager=mgr, pool_name="claude", run_id="r4", data_dir=tmp_path,
    )
    assert result["status"] == "pool_exhausted"
    assert called == []
    events = _events(tmp_path, "r4")
    assert [e["event"] for e in events] == ["pool_exhausted"]


def test_run_with_pool_picks_model_and_runs(tmp_path: Path) -> None:
    mgr = PoolManager({"models": {"claude": {"order": ["sonnet"]}, "gpt": {"order": []}, "cross_pool_fallback": False}})

    def argv_builder(model: str) -> list[str]:
        return [sys.executable, "-c", f"print('model={model}')"]

    result = runner.run_with_pool(
        argv_builder, pool_manager=mgr, pool_name="claude", run_id="r5", data_dir=tmp_path,
    )
    assert result["status"] == "ok"
    assert result["model"] == "sonnet"
    assert result["pool"] == "claude"
    assert "model=sonnet" in result["stdout"]

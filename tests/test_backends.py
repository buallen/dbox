"""本地 agent 后端：模型池 claude → Claude Code，gpt → Codex（12-02 Kan：要能驱动本地 codex/gpt，且用 yolo）。"""
import json
import sys
from pathlib import Path

from dbox import db as db_mod
from dbox.agents import backends
from dbox.agents import generate

FAKE_CODEX = str(Path(__file__).parent / "fixtures" / "fake_codex.py")


def _cfg(**codex):
    return {"agent": {"pool": "gpt", "timeout": 30},
            "models": {"claude": {"order": []}, "gpt": {"order": ["gpt-test"]}, "cross_pool_fallback": False},
            "codex": {"cli": FAKE_CODEX, **codex}, "claude": {"cli": "claude"}}


def test_pool_picks_the_backend():
    assert backends.backend_for("claude") == "claude"
    assert backends.backend_for("gpt") == "codex"


def test_codex_runs_in_yolo_mode_by_default(tmp_path):
    for argv in (backends.think_argv(_cfg(), "gpt", "gpt-test", tmp_path / "a"),
                 backends.run_argv(_cfg(), "gpt", "gpt-test", tmp_path / "a")):
        assert argv[:5] == [FAKE_CODEX, "exec", "--ignore-user-config", "-m", "gpt-test"]
        assert "--dangerously-bypass-approvals-and-sandbox" in argv and "-s" not in argv
        assert argv[-1] == "-" and argv[argv.index("-o") + 1] == str(tmp_path / "a")
    sandboxed = backends.run_argv(_cfg(sandbox="read-only"), "gpt", "m", tmp_path / "a")
    assert "--dangerously-bypass-approvals-and-sandbox" not in sandboxed and sandboxed[sandboxed.index("-s") + 1] == "read-only"


def test_claude_backend_is_unchanged(tmp_path):
    argv = backends.think_argv({"claude": {"cli": "claude"}}, "claude", "m", tmp_path / "a")
    assert argv[:4] == ["claude", "--print", "--model", "m"] and "--json-schema" in argv


def test_think_through_codex_reads_the_answer_file_not_the_transcript(tmp_path, monkeypatch):
    log = tmp_path / "codex.log"
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    conn = db_mod.connect(tmp_path)
    item = {"id": "D01", "title": "核对数字", "status": "todo", "next": "回复对方", "watch": [], "history": []}
    result = generate.generate(conn, item, data_dir=tmp_path, config=_cfg(), force=True)
    assert result["status"] == "ok", result
    assert result["options"][0]["title"] == "回复对方差异明细"
    call = json.loads(log.read_text().splitlines()[-1])
    assert "--dangerously-bypass-approvals-and-sandbox" in call["argv"]
    assert "JSON" in call["prompt_head"] or call["prompt_head"]      # system prompt is on stdin


def test_dbox_run_through_codex(tmp_path, monkeypatch):
    import subprocess
    monkeypatch.setenv("FAKE_CODEX_MODE", "run")
    cfg_dir = tmp_path / "xdg" / "dbox"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "config.toml").write_text(
        f'[agent]\npool = "gpt"\n[models.gpt]\norder = ["gpt-test"]\n[codex]\ncli = "{FAKE_CODEX}"\n')
    data = tmp_path / "data"
    data.mkdir()
    (data / "items.json").write_text(json.dumps({"version": 1, "items": [
        {"id": "D01", "title": "核对数字", "status": "todo", "next": "核对", "watch": [], "history": []}]},
        ensure_ascii=False))
    env = {"XDG_CONFIG_HOME": str(tmp_path / "xdg"), "PATH": "/usr/bin:/bin", "FAKE_CODEX_MODE": "run",
           "HOME": str(tmp_path)}
    proc = subprocess.run([sys.executable, "-m", "dbox", "--data", str(data), "run", "D01"],
                          capture_output=True, text=True, env=env, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    conn = db_mod.connect(data)
    row = conn.execute("SELECT status, model, report_json FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    assert row["status"] == "done" and row["model"] == "gpt-test"
    assert "核对完成" in row["report_json"]


def test_claude_agent_runs_bypass_permissions_by_default(tmp_path):
    argv = backends.run_argv({"claude": {"cli": "claude"}}, "claude", "m", tmp_path / "a")
    assert argv == ["claude", "--print", "--model", "m", "--permission-mode", "bypassPermissions"]
    argv = backends.run_argv({"claude": {"cli": "claude", "permission_mode": "acceptEdits"}}, "claude", "m", tmp_path / "a")
    assert argv[-1] == "acceptEdits"


def test_codex_extra_args_and_opting_out_of_isolation(tmp_path):
    cfg = _cfg(args=["-c", 'model_provider="corp"'], ignore_user_config=False)
    argv = backends.run_argv(cfg, "gpt", "m", tmp_path / "a")
    assert argv[:4] == [FAKE_CODEX, "exec", "-c", 'model_provider="corp"'] and "--ignore-user-config" not in argv


def test_a_model_at_capacity_falls_back_to_the_next_one(tmp_path):
    from dbox.agents import runner
    from dbox.agents.pool import PoolManager
    script = tmp_path / "flaky"
    script.write_text('#!/bin/sh\nif [ "$1" = "busy-model" ]; then echo "ERROR: Selected model is at capacity." >&2; exit 1; fi\necho ok-from-$1\n')
    script.chmod(0o755)
    pm = PoolManager({"models": {"gpt": {"order": ["busy-model", "good-model"]}}})
    res = runner.run_with_pool(lambda m: [str(script), m], pool_manager=pm, pool_name="gpt",
                               run_id="t1", data_dir=tmp_path)
    assert res["status"] == "ok" and res["model"] == "good-model" and "ok-from-good-model" in res["stdout"]


def test_a_real_failure_is_not_retried_on_another_model(tmp_path):
    from dbox.agents import runner
    from dbox.agents.pool import PoolManager
    script = tmp_path / "broken"
    script.write_text('#!/bin/sh\necho "syntax error in your prompt" >&2\nexit 1\n')
    script.chmod(0o755)
    pm = PoolManager({"models": {"gpt": {"order": ["a", "b"]}}})
    res = runner.run_with_pool(lambda m: [str(script), m], pool_manager=pm, pool_name="gpt",
                               run_id="t2", data_dir=tmp_path)
    assert res["status"] != "ok" and res["model"] == "a"

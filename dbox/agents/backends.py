"""Which local agent CLI does the work: Claude Code or Codex (OpenAI GPT).

The model pool picks the backend: `claude` → the `claude` CLI (`claude.cli`),
`gpt` → the Codex CLI (`codex.cli`, `codex exec`). Both run on your own
machine with your own login; dbox only builds the command line and reads the
answer back.

Codex has no `--system-prompt` and prints a formatted transcript rather than
JSON, so for it the system prompt is prepended to stdin and the final answer is
taken from the file `-o/--output-last-message` writes (verified against the
Codex CLI reference, 2026-12-02).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import prompts as prompts_mod

BACKEND_FOR_POOL = {"claude": "claude", "gpt": "codex"}


def backend_for(pool_name: str) -> str:
    return BACKEND_FOR_POOL.get(pool_name, "claude")


def _model_flag(flag: str, model: str) -> list[str]:
    """Model "default" means: let the CLI use its own default model (so a fresh
    `dbox init` never hard-codes a model name that goes stale)."""
    return [] if model in ("", "default") else [flag, model]


def agent_cli(config: dict[str, Any], pool_name: str) -> str:
    """The executable this pool needs on PATH (`dbox doctor`, `dbox init`)."""
    if backend_for(pool_name) == "codex":
        return _codex_cli(config)
    return str((config.get("claude") or {}).get("cli") or "claude")


def _codex_cli(config: dict[str, Any]) -> str:
    return str((config.get("codex") or {}).get("cli") or "codex")


def _codex_base(config: dict[str, Any]) -> list[str]:
    """`codex exec` plus isolation and the user's extra args.

    `codex.ignore_user_config` (default true) adds `--ignore-user-config`: an
    unattended run must not load personal hooks or MCP servers that wait for a
    human (12-02: a terminal app's permission hook hung every tool call). Login
    lives in auth.json, which is still read. Anyone on a custom provider puts
    it back through `codex.args` (e.g. `-c model_provider="..."`)."""
    codex_cfg = config.get("codex") or {}
    argv = [_codex_cli(config), "exec"]
    if codex_cfg.get("ignore_user_config", True):
        argv.append("--ignore-user-config")
    return argv + [str(a) for a in (codex_cfg.get("args") or [])]


def _codex_mode(config: dict[str, Any]) -> list[str]:
    """`codex.sandbox`: "yolo" (default, Kan 12-02: no sandbox, no approval
    prompts — `--dangerously-bypass-approvals-and-sandbox`, a.k.a. `--yolo`), or a
    sandbox name (read-only / workspace-write / danger-full-access)."""
    mode = str((config.get("codex") or {}).get("sandbox") or "yolo")
    # `--yolo` is only an alias in newer Codex releases; the long flag works in all of them
    return ["--dangerously-bypass-approvals-and-sandbox"] if mode == "yolo" else ["-s", mode]


def think_argv(config: dict[str, Any], pool_name: str, model: str, out_path: Path) -> list[str]:
    """Option generation: answer in JSON."""
    if backend_for(pool_name) == "codex":
        return [*_codex_base(config), *_model_flag("-m", model), *_codex_mode(config), "--skip-git-repo-check",
                "--ephemeral", "-o", str(out_path), "-"]
    cli = str((config.get("claude") or {}).get("cli") or "claude")
    return [
        cli, "--print", *_model_flag("--model", model),
        "--output-format", "json",
        "--json-schema", json.dumps(prompts_mod.RESULT_SCHEMA, ensure_ascii=False),
        "--system-prompt", prompts_mod.SYSTEM,
        "--tools", "",
        "--safe-mode", "--strict-mcp-config",
    ]


def think_prompt(pool_name: str, prompt: str) -> str:
    if backend_for(pool_name) == "codex":
        return (prompts_mod.SYSTEM + "\n\n" + prompt
                + "\n\nAnswer with one JSON object only, matching this JSON Schema:\n"
                + json.dumps(prompts_mod.RESULT_SCHEMA, ensure_ascii=False))
    return prompt


def run_argv(config: dict[str, Any], pool_name: str, model: str, out_path: Path) -> list[str]:
    """An agent run (`dbox run`): may use tools (Codex: per `codex.sandbox`, default yolo)."""
    if backend_for(pool_name) == "codex":
        return [*_codex_base(config), *_model_flag("-m", model), *_codex_mode(config), "--skip-git-repo-check",
                "--ephemeral", "-o", str(out_path), "-"]
    claude_cfg = config.get("claude") or {}
    cli = str(claude_cfg.get("cli") or "claude")
    # Kan 12-02：Claude 跑 agent 也用 bypass permissions（不弹权限确认）；可配置
    mode = str(claude_cfg.get("permission_mode") or "bypassPermissions")
    return [cli, "--print", *_model_flag("--model", model), "--permission-mode", mode]


def read_answer(pool_name: str, result: dict[str, Any], out_path: Path) -> str:
    """The agent's final answer: stdout for Claude, the `-o` file for Codex."""
    if backend_for(pool_name) == "codex":
        try:
            return out_path.read_text(encoding="utf-8")
        except OSError:
            return ""
    return str(result.get("stdout") or "")

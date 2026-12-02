"""TOML-backed config with defaults and `DBOX_*` environment overrides."""
from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any

from . import paths

ENV_PREFIX = "DBOX_"

DEFAULTS: dict[str, Any] = {
    "lang": "zh",
    "policy": "balanced",
    "data_dir": None,
    # Watcher command/credential sources (dbox/watchers/*.py) — never hardcoded,
    # so a different account, or a fake command in tests, can be swapped in.
    "lark": {
        "cli": "lark-cli", "user_id": "",
        # Lark bot credentials for dbox/lark/client.py. `app_secret_cmd` is a
        # shell command whose stdout is the app secret (e.g. `secret LARK_APP_SECRET`)
        # — never stored in this file in plaintext, same reasoning as jira.token_cmd below.
        "app_id": "", "app_secret_cmd": "", "api_base": "https://open.larksuite.com/open-apis",
        # Do-not-disturb window for `dbox lark push` (local time, "HH:MM").
        # Both empty = no window, i.e. a push goes out whenever it's asked to;
        # `quiet_from` later than `quiet_to` means the window crosses midnight.
        "quiet_from": "", "quiet_to": "",
    },
    # Who the agent may answer without asking first (dbox/policy.py:
    # contact_whitelisted). Entries are matched against a reply action's `to`
    # or, when it has none, against every name in the item's `who` field.
    # Empty = nobody, so a fresh install never auto-sends under `balanced`.
    "contacts": {"whitelist": []},
    "jira": {"base_url": "", "user_cmd": "secret JIRA_USER", "token_cmd": "secret JIRA_API_TOKEN"},
    "github": {"cli": "gh", "user": ""},
    # `cli` is the executable `dbox run` invokes (see dbox/cli.py:cmd_run) —
    # config-driven like lark.cli/github.cli so a fake command can stand in
    # during tests instead of the real `claude` binary.
    # `permission_mode` is what `dbox run` passes as `--permission-mode`:
    # "bypassPermissions" (default — no permission prompts), or e.g.
    # "acceptEdits" / "default". Option generation runs with no tools at all.
    "claude": {"home": "~/.claude", "cli": "claude", "permission_mode": "bypassPermissions"},
    # Codex CLI (OpenAI GPT models), used when the pool is "gpt"
    # (dbox/agents/backends.py). `sandbox`: "yolo" (default — no sandbox, no
    # approval prompts, `codex exec --yolo`) or read-only / workspace-write /
    # danger-full-access.
    # `ignore_user_config` (default true) runs codex with --ignore-user-config so
    # personal hooks / MCP servers that wait for a human can't hang an
    # unattended run; `args` are extra arguments (e.g. a custom provider via -c).
    "codex": {"cli": "codex", "sandbox": "yolo", "ignore_user_config": True, "args": []},
    # External execution engine (dbox/engine.py). When `cmd` is set, the TUI
    # hands every write it would otherwise do itself — executing an option,
    # close/done/waiting/snooze/restore, generating options, turning typed text
    # into actions, triggering a refresh — to this command instead: one verb as
    # the last argv, a JSON payload on stdin, a JSON reply on stdout. Lets an
    # existing decision-box backend keep owning the data while dbox is only the
    # front end. Empty = dbox does everything itself.
    "engine": {"cmd": "", "timeout": 600},
    # Option generation (dbox/agents/generate.py, `dbox think`): which model
    # pool to ask, and how long one generation may take before it's killed.
    "agent": {"pool": "claude", "timeout": 180},
    # Model pools for dbox/agents/pool.py. Each pool degrades in list order and
    # never substitutes for the other pool unless cross_pool_fallback=true.
    "models": {
        "claude": {"order": []},
        "gpt": {"order": []},
        "cross_pool_fallback": False,
    },
    # TUI dashboard header (dbox/tui/app.py:collect_stats).
    # `identity` replaces the auto-detected `user · host` in the header's bottom
    # right — set it to anything (or "-" to blank the slot) when recording
    # screencasts, so a demo never shows a real account or machine name.
    # `refresh_interval` is how often `dbox refresh` is expected to run, in
    # seconds; the header's `↻ Ns` countdown is measured against it.
    # `theme`: "mono" (black / white / grey only, the default) or "color"
    # (bright ANSI accents). `DBOX_THEME` overrides it.
    "ui": {"identity": "", "refresh_interval": 300, "theme": "mono"},
    # Screenshot renderer (tools/shot.py). `font` pins the TrueType face used to
    # rasterize the character grid, as a path with an optional `#index` for a
    # TTC collection (e.g. "~/Library/Fonts/Sarasa-SuperTTC.ttc#217"); empty
    # means "probe the built-in candidate list". `DBOX_SHOT_FONT` overrides it.
    "shot": {"font": ""},
    # Per-item overrides, e.g. `[items.D12]\npolicy = "conservative"`. Item ids
    # are free-form (not known at schema-definition time), so this table's
    # keys are exempt from the unknown-key check; only the per-item fields
    # (currently just `policy`) are validated.
    "items": {},
}

_ITEM_OVERRIDE_SCHEMA: dict[str, Any] = {"policy": "balanced"}


class ConfigError(ValueError):
    pass


def _load_toml(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open("rb") as f:
        try:
            return tomllib.load(f)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"invalid TOML in {path}: {exc}") from exc


def _validate(data: dict, defaults: dict = DEFAULTS, prefix: str = "") -> None:
    for key, value in data.items():
        if prefix == "" and key == "items":
            if not isinstance(value, dict):
                raise ConfigError("items must be a table")
            for item_id, item_cfg in value.items():
                if not isinstance(item_cfg, dict):
                    raise ConfigError(f"items.{item_id} must be a table")
                _validate(item_cfg, _ITEM_OVERRIDE_SCHEMA, prefix=f"items.{item_id}.")
            continue
        if key not in defaults:
            raise ConfigError(f"unknown config key: {prefix}{key}")
        if isinstance(defaults[key], dict):
            if not isinstance(value, dict):
                raise ConfigError(f"{prefix}{key} must be a table")
            _validate(value, defaults[key], prefix=f"{prefix}{key}.")


def _merge(defaults: dict, override: dict) -> dict:
    merged = dict(defaults)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _env_overrides() -> dict:
    """Only scalar top-level keys (lang/policy/data_dir) are env-overridable;
    nested tables (lark/jira/...) are configured via the TOML file only."""
    overrides: dict[str, Any] = {}
    for key, default in DEFAULTS.items():
        if isinstance(default, dict):
            continue
        env_name = ENV_PREFIX + key.upper()
        if env_name in os.environ:
            overrides[key] = os.environ[env_name]
    return overrides


def load(path: Path | None = None) -> dict:
    path = path or paths.config_file()
    file_data = _load_toml(path)
    _validate(file_data)
    merged = _merge(DEFAULTS, file_data)
    merged.update(_env_overrides())
    return merged

"""XDG path resolution for dbox's config and data directories."""
from __future__ import annotations

import os
from pathlib import Path


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else Path.home() / ".config"
    return root / "dbox"


def config_file() -> Path:
    return config_dir() / "config.toml"


def default_data_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base) if base else Path.home() / ".local" / "share"
    return root / "dbox"


def resolve_data_dir(cli_override: str | None = None, config: dict | None = None) -> Path:
    """Priority: --data CLI flag > `DBOX_DATA_DIR` > config file `data_dir` key > XDG default.
    (`config.load()` already folds `DBOX_DATA_DIR` into `data_dir`; it is read here
    too so a caller holding a config dict without env overrides still agrees —
    the engine passes the data directory to its child processes this way.)"""
    if cli_override:
        return Path(cli_override).expanduser()
    configured = os.environ.get("DBOX_DATA_DIR") or (config or {}).get("data_dir")
    if configured:
        return Path(configured).expanduser()
    return default_data_dir()

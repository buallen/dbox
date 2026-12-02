"""`items.json` read/write with an exclusive file lock and mtime-based hot reload.

Ported from `locked()` / `load()` / `save()` in the legacy `~/bin/dbox` script.
"""
from __future__ import annotations

import fcntl
import json
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

EMPTY_DB: dict[str, Any] = {"version": 1, "items": [], "last_refresh": None}


class Store:
    """Reads/writes `items.json` inside a data directory."""

    def __init__(self, data_dir: Path | str) -> None:
        self.data_dir = Path(data_dir).expanduser()
        self.data_file = self.data_dir / "items.json"
        self.lock_file = self.data_dir / ".lock"
        self._cache: dict[str, Any] | None = None
        self._cache_mtime: float | None = None

    @contextmanager
    def locked(self, timeout: float | None = None) -> Iterator[None]:
        """Exclusive write lock. `timeout=None` waits forever; a number raises
        `TimeoutError` if the lock isn't free in time (used by callers that must not
        block indefinitely behind a long-running refresh/agent run)."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        with self.lock_file.open("w") as lf:
            if timeout is None:
                fcntl.flock(lf, fcntl.LOCK_EX)
            else:
                deadline = time.time() + timeout
                while True:
                    try:
                        fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except OSError:
                        if time.time() >= deadline:
                            raise TimeoutError("数据被另一进程写入，等待超时")
                        time.sleep(0.05)
            try:
                yield
            finally:
                fcntl.flock(lf, fcntl.LOCK_UN)

    def load(self, *, force: bool = False) -> dict[str, Any]:
        """Load `items.json`, caching by mtime ("热读") so unchanged reads are free."""
        if not self.data_file.exists():
            # A fresh literal, not `dict(EMPTY_DB)` — that shallow copy would
            # still share EMPTY_DB's `items` list object, so a caller that
            # mutates the returned list in place (e.g. `data.setdefault("items",
            # []).append(...)`) would corrupt every other store that hasn't
            # written a file yet, for the lifetime of the process.
            return {"version": 1, "items": [], "last_refresh": None}
        mtime = self.data_file.stat().st_mtime
        if not force and self._cache is not None and self._cache_mtime == mtime:
            return self._cache
        with self.data_file.open(encoding="utf-8") as f:
            data = json.load(f)
        self._cache = data
        self._cache_mtime = mtime
        return data

    def save(self, data: dict[str, Any]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.data_file.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        tmp.replace(self.data_file)
        self._cache = data
        self._cache_mtime = self.data_file.stat().st_mtime

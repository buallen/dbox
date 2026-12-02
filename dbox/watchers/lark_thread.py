"""Lark 话题 watcher — `lark-cli` path comes from config `lark.cli`; ported
from legacy `check_lark_thread()`."""
from __future__ import annotations

from typing import Any

from ..models import Watch
from . import base, _lark


def key(watch: Watch) -> str:
    return watch.extra.get("thread", "")


def fetch(watch: Watch, config: dict[str, Any]) -> base.WatchState:
    thread = watch.extra.get("thread", "")
    my_id = (config.get("lark") or {}).get("user_id", "")
    msgs, err = _lark.list_messages(
        config, ["+threads-messages-list", "--thread", thread, "--sort", "desc", "--page-size", "20"]
    )
    if err:
        return base.WatchState(error=err)
    briefs = [_lark.brief(m, my_id) for m in msgs]
    briefs.sort(key=lambda m: m["time"])
    return _lark.snapshot(briefs)


base.register("lark_thread", key=key, fetch=fetch)

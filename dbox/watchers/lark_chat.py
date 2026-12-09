"""Lark 群/私聊 watcher — `lark-cli` path comes from config `lark.cli`; ported
from legacy `check_lark_chat()` + `lark_snapshot()`."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from .. import config as config_mod
from ..models import Watch
from . import base, _lark


def key(watch: Watch) -> str:
    frm = ",".join(watch.extra.get("from") or [])
    return f"{watch.extra.get('chat', '')}|{frm}|{watch.extra.get('since', '')}"


def fetch(watch: Watch, config: dict[str, Any]) -> base.WatchState:
    chat = watch.extra.get("chat", "")
    my_id = (config.get("lark") or {}).get("user_id", "")
    start = watch.extra.get("since") or (
        datetime.now(config_mod.tzinfo(config)) - timedelta(days=3)).isoformat(timespec="seconds")   # [time] tz
    msgs, err = _lark.list_messages(
        config, ["+chat-messages-list", "--chat-id", chat, "--start", start, "--sort", "desc", "--page-size", "30"]
    )
    if err:
        return base.WatchState(error=err)
    briefs = [_lark.brief(m, my_id) for m in msgs]
    frm = watch.extra.get("from")
    if frm:
        briefs = [b for b in briefs if b["mine"] or b["who"] in frm]
    briefs.sort(key=lambda m: m["time"])
    return _lark.snapshot(briefs)


base.register("lark_chat", key=key, fetch=fetch)

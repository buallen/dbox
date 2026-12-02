"""Claude 交互式会话 watcher — reads the session JSONL tail directly off disk
(no external command); ported from legacy `check_claude_session()` /
`_session_tail()`. The session root comes from config `claude.home`
(default `~/.claude`). "Alive" is approximated from how recently the session
file was written rather than scanning `ps` for a matching process — this
keeps the watcher dependency-free and unit-testable.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any

from ..models import Watch
from . import base

_TAIL_BYTES = 200_000
_ALIVE_IDLE_SECONDS = 15 * 60  # no write in 15min -> treat the session as ended


def key(watch: Watch) -> str:
    return watch.extra.get("sid", "")


def _resolve_path(watch: Watch, config: dict[str, Any]) -> str:
    path = watch.extra.get("path") or ""
    if path and os.path.exists(path):
        return path
    sid = watch.extra.get("sid", "")
    home = os.path.expanduser((config.get("claude") or {}).get("home", "~/.claude"))
    projects = os.path.join(home, "projects")
    if not sid or not os.path.isdir(projects):
        return ""
    target = f"{sid}.jsonl"
    for root, _dirs, files in os.walk(projects):
        if target in files:
            return os.path.join(root, target)
    return ""


def _tail(path: str) -> list[dict[str, Any]]:
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - _TAIL_BYTES))
            raw = f.read().decode("utf-8", "replace").splitlines()[1:]
    except OSError:
        return []
    msgs: list[dict[str, Any]] = []
    for line in raw:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") not in ("user", "assistant") or d.get("isSidechain") or d.get("isMeta"):
            continue
        content = (d.get("message") or {}).get("content")
        texts = []
        if isinstance(content, str):
            texts.append(content)
        for c in content if isinstance(content, list) else []:
            if isinstance(c, dict) and c.get("type") == "text":
                texts.append(c.get("text") or "")
        text = "\n".join(texts).strip()
        if not text or text.startswith("[Request interrupted"):
            continue
        msgs.append({
            "id": d.get("uuid"), "time": d.get("timestamp") or "",
            "who": "我" if d["type"] == "user" else "Claude",
            "mine": d["type"] == "user", "text": text[:3000],
        })
    return msgs


def fetch(watch: Watch, config: dict[str, Any]) -> base.WatchState:
    path = _resolve_path(watch, config)
    if not path:
        return base.WatchState(error="找不到这个会话的记录")
    recent = _tail(path)[-5:]
    last = recent[-1] if recent else None
    alive = time.time() - os.path.getmtime(path) < _ALIVE_IDLE_SECONDS
    ball = bool(last and not last["mine"])
    summary = f"最新 {last['time']} {last['who']}" if last else "无对话"
    if ball:
        summary += "（Claude 在等你回复）"
    if not alive:
        summary += "；会话已结束"
    return base.WatchState(
        summary=summary, ball_in_my_court=ball and alive, recent=recent, fingerprint=last["id"] if last else ""
    )


base.register("claude_session", key=key, fetch=fetch)

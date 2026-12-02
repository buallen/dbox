"""Shared helpers for the two Lark-message watchers (`lark_chat`, `lark_thread`):
listing messages via `lark-cli`, shaping them, and deriving the ball-in-my-court
snapshot. Not a watcher type itself — nothing here is registered.
"""
from __future__ import annotations

import json
from typing import Any

from . import base


def cli_path(config: dict[str, Any]) -> str:
    return (config.get("lark") or {}).get("cli", "lark-cli")


def list_messages(config: dict[str, Any], args: list[str]) -> tuple[list[dict] | None, str | None]:
    out, err = base.run_command([cli_path(config), "im"] + args + ["--as", "user", "--no-reactions"])
    if err:
        return None, err
    try:
        data = json.loads(out or "")
    except ValueError:
        return None, "无法解析 lark-cli 输出"
    if not data.get("ok"):
        return None, str(data.get("error"))[:300]
    d = data.get("data") or {}
    return d.get("messages") or d.get("items") or [], None


def brief(message: dict[str, Any], my_id: str) -> dict[str, Any]:
    sender = message.get("sender") or {}
    is_mine = bool(my_id) and sender.get("id") == my_id
    who = "我" if is_mine else (sender.get("name") or sender.get("sender_type") or "?")
    return {
        "id": message.get("message_id"),
        "time": message.get("create_time") or "",
        "who": who,
        "mine": is_mine,
        "text": base.clean_text(message.get("content"))[:3000],
    }


def snapshot(msgs: list[dict[str, Any]]) -> base.WatchState:
    last = msgs[-1] if msgs else None
    last_other = next((m for m in reversed(msgs) if not m["mine"]), None)
    last_mine = next((m for m in reversed(msgs) if m["mine"]), None)
    ball = bool(last_other and (last_mine is None or last_other["time"] > last_mine["time"]))
    summary = "无消息"
    if last:
        summary = f"最新 {last['time']} {last['who']}：{last['text'][:80]}"
        if ball:
            summary += "（对方在等你回）"
    return base.WatchState(
        summary=summary, ball_in_my_court=ball, recent=msgs[-5:], fingerprint=last["id"] if last else ""
    )

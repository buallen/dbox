"""邮件会话 watcher — `lark-cli` path comes from config `lark.cli`; ported
from legacy `check_mail_thread()`."""
from __future__ import annotations

import json
import re
from typing import Any

from ..models import Watch
from . import base

_QUOTE_SPLIT = re.compile(
    r"发件人[:：]|\nFrom:\s|-{3,}\s*Original Message|On [^\n]{5,80} wrote:|在 [^\n]{5,80}写道"
)


def key(watch: Watch) -> str:
    return watch.extra.get("thread", "")


def _json_tip(out: str | None) -> dict[str, Any] | None:
    """`lark-cli` 偶尔在 JSON 前多打一行 tip:，从第一个 `{` 开始解析。"""
    i = (out or "").find("{")
    if i < 0:
        return None
    try:
        return json.loads(out[i:])
    except ValueError:
        return None


def fetch(watch: Watch, config: dict[str, Any]) -> base.WatchState:
    thread = watch.extra.get("thread", "")
    cli = (config.get("lark") or {}).get("cli", "lark-cli")
    out, err = base.run_command([cli, "mail", "+thread", "--thread-id", thread, "--html=false", "--as", "user"])
    if err:
        return base.WatchState(error=err)
    data = _json_tip(out)
    d = (data or {}).get("data") if data else None
    if not d:
        return base.WatchState(error="无法解析邮件会话")
    msgs = sorted(d.get("messages") or [], key=lambda m: int(m.get("internal_date") or 0))
    recent = []
    for m in msgs[-5:]:
        frm = m.get("head_from") or {}
        who = frm.get("name") or frm.get("mail_address") or "?"
        mine = m.get("folder_id") in ("SENT", "DRAFT")
        body = m.get("body_plain_text") or m.get("body_preview") or ""
        body = _QUOTE_SPLIT.split(body, maxsplit=1)[0]
        cc = ", ".join(x.get("mail_address", "") for x in (m.get("cc") or []) if isinstance(x, dict))
        recent.append({
            "id": m.get("message_id"), "time": str(m.get("internal_date") or ""),
            "who": "我" if mine else who, "mine": mine,
            "text": f"[{m.get('subject', '')}]" + (f"（抄送 {cc}）" if cc else "") + " " + base.clean_text(body)[:3000],
        })
    last = recent[-1] if recent else None
    ball = bool(last and not last["mine"])
    summary = f"{len(msgs)} 封；最新 {last['who']}" if last else "无邮件"
    if ball:
        summary += "（对方已回信）"
    return base.WatchState(
        summary=summary, ball_in_my_court=ball, recent=recent,
        fingerprint=f"{len(msgs)}|{last['id'] if last else ''}",
    )


base.register("mail_thread", key=key, fetch=fetch)

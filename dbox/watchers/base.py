"""Watcher plugin interface + registry.

Each watcher module exposes a `key(watch) -> str` (identity key used to dedupe
watches shared by several items, e.g. two items both tracking the same Lark
chat) and `fetch(watch, config) -> WatchState` (does the actual lookup).
External command paths and credential-fetch commands always come from
`config`, never hardcoded, so a different Lark/Jira/GitHub account — or a
fake command in tests — can be swapped in without touching the watcher code.
`fetch()` should report failure via `WatchState(error=...)` rather than
raising, so one bad watch can't abort a whole refresh; callers additionally
guard against stray exceptions (see `dbox/refresh.py`).
"""
from __future__ import annotations

import html
import re
import subprocess
from dataclasses import dataclass, field
from typing import Any, Callable, NamedTuple

from ..models import Watch

KeyFn = Callable[[Watch], str]
FetchFn = Callable[[Watch, dict[str, Any]], "WatchState"]


@dataclass
class WatchState:
    """Normalized result of checking one watch, applied onto `Item.watch_state[key]`."""

    summary: str = ""
    ball_in_my_court: bool = False
    recent: list[dict[str, Any]] = field(default_factory=list)
    closed_hint: bool = False
    error: str | None = None
    fingerprint: str = ""


class WatcherPlugin(NamedTuple):
    key: KeyFn
    fetch: FetchFn


# What to call each watch type in front of a person. Lives here rather than in
# one of the two surfaces that need it (`dbox/tui/app.py`'s source line and
# `dbox/lark/cards.py`'s source links), so a card and the terminal never
# disagree about what a watch is called.
WATCH_LABELS: dict[str, str] = {
    "lark_chat": "Lark 会话",
    "lark_thread": "Lark 话题",
    "claude_session": "Claude 会话",
    "jira": "Jira",
    "gh_pr": "GitHub PR",
    "mail_thread": "邮件",
    "lark_task": "Lark 任务",
}


def watch_label(watch_type: str, label: str = "") -> str:
    """`「Lark 会话：发布群」` — the readable name of one watch, falling back to
    the type's own label when the watch carries no name of its own."""
    kind = WATCH_LABELS.get(watch_type, watch_type or "来源")
    return f"{kind}：{label}" if label else kind


_REGISTRY: dict[str, WatcherPlugin] = {}


def register(watch_type: str, *, key: KeyFn, fetch: FetchFn) -> None:
    _REGISTRY[watch_type] = WatcherPlugin(key=key, fetch=fetch)


def get(watch_type: str) -> WatcherPlugin | None:
    return _REGISTRY.get(watch_type)


def registered_types() -> list[str]:
    return sorted(_REGISTRY)


def run_command(args: list[str], timeout: float = 60) -> tuple[str | None, str | None]:
    """Run an external command, returning (stdout, error). Ported from legacy `run()`."""
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - external tool, any failure is a watch error
        return None, str(exc)
    if result.returncode != 0:
        return None, (result.stderr or result.stdout)[-300:]
    return result.stdout, None


def clean_text(text: str | None) -> str:
    """Strip HTML tags, unescape entities, and collapse whitespace. Ported from legacy `clean()`."""
    stripped = re.sub(r"<[^>]+>", " ", text or "")
    unescaped = html.unescape(stripped)
    return re.sub(r"\s+", " ", unescaped).strip()


def default_label(watch: Watch) -> str:
    """Human-readable fallback label when the watch itself has no explicit `label`.
    Ported from legacy `watch_label()`."""
    extra = watch.extra
    if watch.type == "lark_thread":
        return f"Lark 话题 {extra.get('thread', '')}"
    if watch.type == "lark_chat":
        return f"Lark 会话 {extra.get('chat', '')}"
    if watch.type == "gh_pr":
        repo = (extra.get("repo") or "").split("/")[-1]
        return f"{repo}#{extra.get('number', '')}"
    if watch.type == "mail_thread":
        return f"邮件 {str(extra.get('thread', ''))[:12]}"
    if watch.type == "lark_task":
        return f"Lark 任务 {str(extra.get('guid', ''))[:8]}"
    if watch.type == "claude_session":
        return f"Claude 会话 {str(extra.get('sid', ''))[:8]}"
    if watch.type == "jira":
        return f"Jira {extra.get('key', '')}"
    return watch.type

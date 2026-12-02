"""Item/Watch/Run dataclasses used by the JSON store (dbox/store.py) and the
agent run log (dbox/db.py). Field names mirror the legacy `~/bin/dbox` /
`dbox_agent.py` JSON shape so data round-trips without loss.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Status(str, Enum):
    TODO = "todo"
    WAITING = "waiting"
    SNOOZED = "snoozed"
    DONE = "done"
    ARCHIVED = "archived"


class Kind(str, Enum):
    FOLLOW_UP = "跟进"
    REPLY = "回复"
    DECIDE = "决定"
    REVIEW = "评审"
    EXECUTE = "执行"


class WatchType(str, Enum):
    LARK_CHAT = "lark_chat"
    LARK_THREAD = "lark_thread"
    CLAUDE_SESSION = "claude_session"
    JIRA = "jira"
    GITHUB_PR = "gh_pr"
    MAIL_THREAD = "mail_thread"
    LARK_TASK = "lark_task"


@dataclass
class Watch:
    """One thing dbox watches for new activity.

    Each watch type keys on different fields (thread/chat/repo+number/key/guid/sid/...),
    so beyond `type` the rest is carried in `extra` rather than one fixed set of columns.
    """

    type: str
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Watch:
        data = dict(data)
        wtype = data.pop("type", "")
        return cls(type=wtype, extra=data)

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, **self.extra}


_ITEM_FIELDS = (
    "id", "title", "kind", "priority", "status", "who", "due", "next", "context",
    "links", "watch", "created", "history", "unread", "changed_at",
)


@dataclass
class Item:
    id: str
    title: str
    kind: str = Kind.FOLLOW_UP.value
    priority: str = "P1"
    status: str = Status.TODO.value
    who: str = ""
    due: str | None = None
    next: str = ""
    context: str = ""
    links: list[str] = field(default_factory=list)
    watch: list[Watch] = field(default_factory=list)
    created: str = ""
    history: list[dict[str, Any]] = field(default_factory=list)
    unread: bool = False
    changed_at: str | None = None
    watch_state: dict[str, Any] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Item:
        data = dict(data)
        raw_watch = data.pop("watch", []) or []
        watch = [Watch.from_dict(w) for w in raw_watch if isinstance(w, dict) and w.get("type")]
        watch_state = data.pop("watch_state", {}) or {}
        known = {name: data.pop(name) for name in _ITEM_FIELDS if name in data}
        return cls(watch=watch, watch_state=watch_state, extra=data, **known)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "title": self.title,
            "kind": self.kind,
            "priority": self.priority,
            "status": self.status,
            "who": self.who,
            "due": self.due,
            "next": self.next,
            "context": self.context,
            "links": self.links,
            "watch": [w.to_dict() for w in self.watch],
            "created": self.created,
            "history": self.history,
            "unread": self.unread,
        }
        if self.changed_at is not None:
            out["changed_at"] = self.changed_at
        if self.watch_state:
            out["watch_state"] = self.watch_state
        out.update(self.extra)
        return out


@dataclass
class Run:
    item_id: str
    instruction: str
    status: str
    id: int | None = None
    prompt: str | None = None
    pid: int | None = None
    model: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    report_json: str | None = None
    error: str | None = None
    cost_usd: float | None = None
    budget_usd: float | None = None
    budget_exceeded: bool = False
    log_path: str | None = None
    consumed: bool = False
    parent_run: int | None = None
    seen: bool = False

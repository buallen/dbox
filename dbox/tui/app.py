"""Main TUI: view-model from the data layer, the four screens (main/decision/
report/splash), and the interactive key loop.

`tools/shot.py` drives `draw()`/`draw_report_fullscreen()`/`draw_splash()`
directly (bypassing `run()`'s `getch()` loop) to render a single static frame
per screenshot, the same way the legacy `dbox_tui.py` was driven by `/tmp/dbox_shot.py`.

Option generation for the embedded decision panel synthesizes a single
option straight from `Item.next` (no agent run has produced real options
yet) and runs it through `dbox.agents.options.normalize()` so its shape —
title clipping, `recommended`, fallback — matches whatever a real
generation will eventually produce through the same function.
"""
from __future__ import annotations

import sqlite3
import curses
import getpass
import html
import json
import re
import socket
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .. import __version__
from .. import db as db_mod
from .. import engine as engine_mod
from ..agents import generate as generate_mod
from ..agents import options as agent_options
from ..agents.pool import POOL_NAMES, PoolManager
from ..models import Item, Status
from ..store import Store
from ..watchers import base as watchers_base
from . import anim, keys, layout, splash, theme, widgets
from ..i18n import tr

_TZ = timezone(timedelta(hours=8))

# Hours of `interaction_events` behind the header's 今日活动柱.
SPARK_HOURS = 10
# Which interaction events count as a 决策 in the header's `N 动作 · M 决策`.
# Everything logged is an 动作; only a confirmed option or an executed action
# is a decision (the names come from the legacy agent's telemetry vocabulary).
DECISION_EVENTS = ("option_confirmed", "action_executed")
# Progress for a run in flight is an estimate against past runs of the same
# item, so it must never claim completion (design-v5.md 仪表头: 封顶 98%).
RUN_PROGRESS_CAP = 0.98
HEADER_BAR_WIDTH = 10

POOL_LABELS: dict[str, str] = {"claude": "Claude", "gpt": "GPT"}

#  Shared with `dbox/lark/cards.py`'s source links — see `watchers/base.py`.
WATCH_LABELS = watchers_base.WATCH_LABELS

TABS: tuple[tuple[str, str], ...] = (
    ("todo", tr("轮到我", "My turn")),
    ("running", tr("执行中", "Running")),
    ("waiting", tr("等对方", "Waiting")),
    ("snoozed", tr("暂缓", "Snoozed")),
    ("ended", tr("已结束", "Closed")),
    ("all", tr("全部", "All")),
)
_ENDED_STATUSES = (Status.DONE.value, Status.ARCHIVED.value)


def _now() -> datetime:
    return datetime.now(_TZ)


def _parse_ts(s: str | None) -> datetime | None:
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=_TZ)
        except ValueError:
            continue
    return None


def relative_age(ts: str | None, now: datetime | None = None) -> str:
    dt = _parse_ts(ts)
    if dt is None:
        return ""
    now = now or _now()
    seconds = int((now - dt).total_seconds())
    if seconds < 0:
        return "0m"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


@dataclass
class Run:
    id: int
    item_id: str
    status: str
    consumed: bool
    report_json: str | None
    error: str | None
    # Read by `_execution_summary()` for the report's 执行过程 section; without
    # them that section raised AttributeError for every item that had a run.
    model: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    # `instruction` titles the detail pane's ▍agent 执行 line; `log_path` is
    # where `dbox/agents/runner.py` appended this run's step events.
    instruction: str | None = None
    log_path: str | None = None
    # Opened in the report view (`App.open_report`). `consumed` means archived;
    # `seen` only means "looked at", which is what clears the 新报告 tag.
    seen: bool = False


_RUN_COLUMNS = ("id, item_id, status, consumed, report_json, error, model, started_at, finished_at, "
                "instruction, log_path, seen")


def _run_from_row(row) -> Run:
    return Run(row["id"], row["item_id"], row["status"], bool(row["consumed"]), row["report_json"],
               row["error"], row["model"], row["started_at"], row["finished_at"],
               row["instruction"], row["log_path"], bool(row["seen"]))


def _latest_run(conn, item_id: str) -> Run | None:
    row = conn.execute(
        f"SELECT {_RUN_COLUMNS} FROM runs WHERE item_id = ? ORDER BY id DESC LIMIT 1",
        (item_id,),
    ).fetchone()
    return None if row is None else _run_from_row(row)


def active_run(conn) -> Run | None:
    """The run the header's `run NNN …` line reports on: the newest one still
    in flight anywhere, not just on the selected item."""
    clause, params = db_mod.in_flight_clause()
    row = conn.execute(
        f"SELECT {_RUN_COLUMNS} FROM runs WHERE {clause} ORDER BY id DESC LIMIT 1", params
    ).fetchone()
    return None if row is None else _run_from_row(row)


@dataclass
class RowVM:
    item: Item
    tag: str
    tag_label: str
    age: str
    source: str
    run: Run | None = None
    # The item's last agent-generated options (dbox/agents/generate.py),
    # snapshotted with the rest of the row so a 150ms frame costs no query.
    # Empty when nothing has been generated for it yet — `options_for()`
    # falls back to the item's own 下一步 only then.
    options: list[dict[str, Any]] = field(default_factory=list)
    # When those options were generated; compared with the latest run's end
    # to tell options made *before* the agent reported (`options_stale`).
    options_at: str = ""

    @property
    def options_stale(self) -> bool:
        """12-02：动作执行完、报告都出来了，显示的还是执行前的选项。
        选项早于最近一次执行结束 → 过时，进决策面板时按报告重新出。"""
        run = self.run
        return bool(self.options and run is not None and run.status in (db_mod.RUN_DONE, db_mod.RUN_FAILED)
                    and run.finished_at and self.options_at and self.options_at < run.finished_at)


def _watch_name(watch) -> str:
    return watch.extra.get("label") or WATCH_LABELS.get(watch.type, watch.type)


def _source_of(item: Item) -> str:
    if item.watch:
        return _watch_name(item.watch[0])
    if item.links:
        return item.links[0]
    return tr("手动添加", "added by hand")


def tracking_label(item: Item) -> str:
    """`Claude 会话 +1` — the first watch point's name plus how many more there
    are, for the detail pane's 人 · 来源 · 跟踪 line."""
    if not item.watch:
        return ""
    rest = len(item.watch) - 1
    return _watch_name(item.watch[0]) + (f" +{rest}" if rest else "")


def latest_messages(item: Item, limit: int = 3) -> list[dict[str, Any]]:
    """Newest `limit` messages across all of the item's watch points, oldest
    first. Ported from the legacy TUI's `latest()`; each message is the
    watcher-supplied `{time, who, text, kan}` dict."""
    msgs: list[dict[str, Any]] = []
    for state in (item.watch_state or {}).values():
        if not isinstance(state, dict):
            continue
        for msg in state.get("recent") or []:
            if isinstance(msg, dict):
                msgs.append(msg)
    msgs.sort(key=lambda m: m.get("time") or "")
    return msgs[-limit:] if limit > 0 else []


_ME_ACTORS = ("kan", "tui", "user", "me")


def unanswered_reply(item: Item) -> dict[str, Any] | None:
    """对方有新回复、而你之后还没动过这一项：返回那条回复，否则 None。

    「动过」= 你自己在会话里发过更晚的消息，或在决策箱里亲手做过操作（history 的
    by 是你）。规则与旧版 `dbox_agent.unanswered_reply` 一致：这种事项即使状态是
    「等对方」，也要回到「轮到我」——否则对方的回复会被藏在等对方里。"""
    msgs = [m for st in (item.watch_state or {}).values() if isinstance(st, dict)
            for m in (st.get("recent") or []) if isinstance(m, dict) and m.get("time")]
    if not msgs:
        return None
    last = max(msgs, key=lambda m: str(m["time"]))
    if last.get("kan") or last.get("me"):
        return None
    mine = [str(h.get("at") or "") for h in item.history if str(h.get("by") or "").lower() in _ME_ACTORS]
    mine += [str(m["time"]) for m in msgs if m.get("kan") or m.get("me")]
    return last if str(last["time"]) > max(mine, default="") else None


def _tag_of(item: Item, run: Run | None) -> tuple[str, str]:
    if item.extra.get("pending_confirm"):
        return "pending_confirm", tr(f"{theme.glyph('pending')} 待确认", f"{theme.glyph('pending')} pending")
    if run is not None:
        if run.status in db_mod.RUN_IN_FLIGHT:
            return "running", tr(f"{theme.glyph('running')} 执行中", f"{theme.glyph('running')} running")
        if run.status == db_mod.RUN_FAILED:
            return "failed", tr(f"{theme.glyph('failed')} 执行失败", f"{theme.glyph('failed')} failed")
        if run.status == db_mod.RUN_DONE and not run.consumed and not run.seen:
            return "new_report", tr(f"{theme.glyph('new_report')} 新报告", f"{theme.glyph('new_report')} new report")
    if item.status == Status.WAITING.value:
        # 以前这里一律写「等你回」，读起来像在等你——实际是在等对方（12-02 反馈）
        if unanswered_reply(item) is not None:
            return "replied", tr(f"{theme.glyph('reply')} 对方回了", f"{theme.glyph('reply')} they replied")
        return "waiting", tr("… 等对方", "… waiting")
    return "", ""


def build_rows(store: Store, conn, *, now: datetime | None = None) -> list[RowVM]:
    data = store.load()
    rows = []
    for raw in data.get("items", []):
        item = Item.from_dict(raw)
        run = _latest_run(conn, item.id)
        latest = None if conn is None else generate_mod.latest(conn, item.id)
        tag, label = _tag_of(item, run)
        rows.append(
            RowVM(
                item=item,
                tag=tag,
                tag_label=label,
                age=relative_age(item.changed_at or item.created, now),
                source=_source_of(item),
                run=run,
                options=(latest or {}).get("options") or [],
                options_at=(latest or {}).get("created_at") or "",
            )
        )
    # Stable sorts keep the store order for exact ties. The second pass makes
    # priority the primary key without reversing the recency within each group.
    oldest = datetime.min.replace(tzinfo=_TZ)
    rows.sort(key=lambda row: _parse_ts(row.item.changed_at or row.item.created) or oldest, reverse=True)
    priority_order = {"P0": 0, "P1": 1, "P2": 2}
    rows.sort(key=lambda row: priority_order.get(row.item.priority, len(priority_order)))
    return rows


def _back_to_me(row: RowVM) -> bool:
    """「等对方」的事项，对方回了你还没动、或有你写的决定待确认 → 显示在「轮到我」。"""
    return row.item.status == Status.WAITING.value and row.tag in ("replied", "pending_confirm")


def rows_for_tab(rows: list[RowVM], tab: str) -> list[RowVM]:
    if tab == "all":
        return rows
    if tab == "todo":
        # agent 正在跑的事项只放「执行中」，不占「轮到我」（12-09 反馈）
        return [r for r in rows if r.tag != "running"
                and (r.item.status == Status.TODO.value or _back_to_me(r))]
    if tab == "running":
        return [r for r in rows if r.tag == "running"]
    if tab == "waiting":
        return [r for r in rows if r.item.status == Status.WAITING.value and not _back_to_me(r)]
    if tab == "snoozed":
        return [r for r in rows if r.item.status == Status.SNOOZED.value]
    if tab == "ended":
        return [r for r in rows if r.item.status in _ENDED_STATUSES]
    return rows


def search_text(item: Item) -> str:
    """`/` 搜索匹配的字段，与 `dbox list --search`（`cli.py:_search_text`）和
    `/dbox search`（`lark/commands.py:_search_text`）保持同一组：编号、标题、人、
    背景、下一步、类型。只比标题会让「搜 D01」一条都搜不到（12-02 T17 pty 冒烟
    照出来的）——而 Lark 侧的注释一直声称两边字段相同。"""
    parts = [item.id, item.title, item.who, item.context, item.next, item.kind]
    return " ".join(p for p in parts if p).lower()


def tab_counts(rows: list[RowVM]) -> dict[str, int]:
    return {key: len(rows_for_tab(rows, key)) for key, _ in TABS}


# ---- dashboard statistics ----


def _duration_label(seconds: float) -> str:
    seconds = max(int(seconds), 0)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m{seconds % 60:02d}s"
    return f"{seconds // 3600}h{seconds % 3600 // 60:02d}m"


def activity_series(conn, now: datetime, hours: int = SPARK_HOURS) -> list[int]:
    """Interaction counts for each of the last `hours` clock hours, oldest first."""
    start = (now - timedelta(hours=hours - 1)).replace(minute=0, second=0, microsecond=0)
    rows = conn.execute(
        "SELECT substr(occurred_at, 1, 13) AS hr, COUNT(*) AS n FROM interaction_events "
        "WHERE occurred_at >= ? GROUP BY hr",
        (start.strftime("%Y-%m-%d %H"),),
    ).fetchall()
    by_hour = {row["hr"]: row["n"] for row in rows}
    return [by_hour.get((start + timedelta(hours=i)).strftime("%Y-%m-%d %H"), 0) for i in range(hours)]


def today_counts(conn, now: datetime) -> tuple[int, int]:
    """`(动作, 决策)` logged since midnight — see `DECISION_EVENTS`."""
    day = now.strftime("%Y-%m-%d")
    actions = conn.execute(
        "SELECT COUNT(*) AS n FROM interaction_events WHERE occurred_at >= ?", (day,)
    ).fetchone()["n"]
    placeholders = ", ".join("?" * len(DECISION_EVENTS))
    decisions = conn.execute(
        f"SELECT COUNT(*) AS n FROM interaction_events WHERE occurred_at >= ? AND event IN ({placeholders})",
        (day, *DECISION_EVENTS),
    ).fetchone()["n"]
    return actions, decisions


def _median_run_seconds(conn, item_id: str) -> float | None:
    rows = conn.execute(
        "SELECT started_at, finished_at FROM runs "
        "WHERE item_id = ? AND finished_at IS NOT NULL ORDER BY id DESC LIMIT 20",
        (item_id,),
    ).fetchall()
    spans = []
    for row in rows:
        started, finished = _parse_ts(row["started_at"]), _parse_ts(row["finished_at"])
        if started and finished and finished > started:
            spans.append((finished - started).total_seconds())
    if not spans:
        return None
    spans.sort()
    mid = len(spans) // 2
    return spans[mid] if len(spans) % 2 else (spans[mid - 1] + spans[mid]) / 2


def _progress_at(median: float | None, started: datetime | None, now: datetime) -> tuple[float, str]:
    """Pure part of `run_progress`: no database access, so the header can
    advance the stopwatch every second off a cached median."""
    if started is None:
        return 0.0, ""
    elapsed = max((now - started).total_seconds(), 0.0)
    ratio = min(elapsed / median, RUN_PROGRESS_CAP) if median else 0.0
    return ratio, _duration_label(elapsed)


def run_progress(conn, run: Run | None, now: datetime) -> tuple[float, str]:
    """`(ratio, elapsed)` for a run in flight. The ratio is `elapsed / median
    duration of this item's finished runs`, capped at `RUN_PROGRESS_CAP`; with
    no finished run to compare against there is no honest estimate, so the
    ratio is 0 and only the stopwatch is shown."""
    if run is None:
        return 0.0, ""
    started = _parse_ts(run.started_at)
    if started is None:
        return 0.0, ""
    return _progress_at(_median_run_seconds(conn, run.item_id), started, now)


def pool_status(cfg: dict[str, Any] | None) -> tuple[tuple[str, int, int], ...]:
    """`(("Claude", 3, 3), ("Gpt", 2, 3))` — per pool, how many models are not
    cooling down out of how many are configured."""
    manager = PoolManager(cfg)
    out = []
    for name in POOL_NAMES:
        pool = manager.pools[name]
        available = sum(1 for model in pool.order if not pool.is_cooled_down(model))
        out.append((POOL_LABELS.get(name, name.capitalize()), available, len(pool.order)))
    return tuple(out)


def identity_label(cfg: dict[str, Any] | None) -> str:
    """`ui.identity` when set ("-" means "show nothing"), else `user · host`."""
    configured = str(((cfg or {}).get("ui") or {}).get("identity") or "").strip()
    if configured:
        return "" if configured == "-" else configured
    try:
        return f"{getpass.getuser()} · {socket.gethostname().split('.')[0]}"
    except OSError:
        return ""


@dataclass
class HeaderStats:
    """Everything the six-row dashboard header shows. The counts come from one
    pass over the store/db (`collect_stats`), but the four time-derived fields —
    clock, refresh countdown, run stopwatch and run progress — have to advance
    every second per design-v5.md's animation table, so `at()` recomputes those
    from the cached snapshot without touching SQLite again."""

    counts: dict[str, int] = field(default_factory=dict)
    total: int = 0
    pending: int = 0
    unread: int = 0
    new_report: int = 0
    running: int = 0
    failed: int = 0
    spark: str = ""
    actions_today: int = 0
    decisions_today: int = 0
    run: Run | None = None
    run_ratio: float = 0.0
    run_elapsed: str = ""
    pools: tuple[tuple[str, int, int], ...] = ()
    notify_ok: bool = False
    # Set when an execution engine sends messages instead of dbox's own Lark
    # bot (`[engine] cmd`): the header then names it rather than saying 未配置.
    notify_via: str = ""
    # 托管模式开始时间（HH:MM 之类），空 = 没在托管
    hosted: str = ""
    # 托管档位：safe = b（只整理）/ full = B（替你拍板并执行）
    hosted_level: str = ""
    watch_points: int = 0
    last_refresh: str = ""
    countdown: int = 0
    clock: str = ""
    identity: str = ""
    # Inputs kept so `at()` can redo the time arithmetic on its own:
    run_started: datetime | None = None
    run_median: float | None = None
    refreshed_at: datetime | None = None
    refresh_interval: float = 0.0

    def at(self, now: datetime | None = None) -> "HeaderStats":
        """A copy of this snapshot with the time-derived fields moved to `now`."""
        now = now or _now()
        ratio, elapsed = _progress_at(self.run_median, self.run_started, now)
        if self.refreshed_at is not None and self.refresh_interval:
            left = self.refresh_interval - (now - self.refreshed_at).total_seconds()
            countdown = max(int(left), 0)
        else:
            countdown = 0
        return replace(self, run_ratio=ratio, run_elapsed=elapsed, countdown=countdown,
                       clock=now.strftime("%m-%d %H:%M"))


def collect_stats(rows: list[RowVM], conn, cfg: dict[str, Any] | None = None,
                  last_refresh: str | None = None, now: datetime | None = None) -> HeaderStats:
    now = now or _now()
    cfg = cfg or {}
    counts = tab_counts(rows)
    run = active_run(conn)
    started = _parse_ts(run.started_at) if run else None
    actions, decisions = today_counts(conn, now)
    refreshed = _parse_ts(last_refresh)
    base = HeaderStats(
        counts=counts,
        total=len(rows),
        pending=sum(1 for r in rows if r.tag == "pending_confirm"),
        unread=sum(1 for r in rows if r.item.unread),
        new_report=sum(1 for r in rows if r.tag == "new_report"),
        running=counts.get("running", 0),
        failed=sum(1 for r in rows if r.tag == "failed"),
        spark=widgets.sparkline(activity_series(conn, now)),
        actions_today=actions,
        decisions_today=decisions,
        run=run,
        pools=pool_status(cfg),
        notify_ok=bool((cfg.get("lark") or {}).get("app_id")) or engine_mod.enabled(cfg),
        notify_via=tr("经执行引擎", "via engine") if engine_mod.enabled(cfg) else "",
        watch_points=sum(len(r.item.watch) for r in rows),
        last_refresh=refreshed.strftime("%H:%M") if refreshed else tr("从未", "never"),
        identity=identity_label(cfg),
        run_started=started,
        run_median=_median_run_seconds(conn, run.item_id) if started is not None else None,
        refreshed_at=refreshed,
        refresh_interval=float(((cfg.get("ui") or {}).get("refresh_interval")) or 0),
    )
    return base.at(now)


def build_ticker(rows: list[RowVM], conn, stats: HeaderStats, limit: int = 6) -> str:
    """The scrolling 动态 line: newest finished runs, newest inbound messages,
    and the last refresh — the same three event sources the header counts,
    rendered as one sentence per event."""
    parts: list[str] = []
    for row in conn.execute(
        "SELECT id, item_id, status FROM runs WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 3"
    ).fetchall():
        verb = tr("完成", "done") if row["status"] == db_mod.RUN_DONE else tr("执行失败", "failed")
        parts.append(f"run {row['id']} {verb} → {row['item_id']}")

    seen: list[tuple[str, str, str]] = []
    for vm in rows:
        for msg in latest_messages(vm.item, 1):
            who = str(msg.get("who") or "").strip()
            if who:
                seen.append((str(msg.get("time") or ""), who, vm.item.id))
    seen.sort(reverse=True)
    parts.extend(tr(f"{who} 回复了 {item_id}", f"{who} replied on {item_id}") for _, who, item_id in seen[:3])

    if stats.watch_points:
        parts.append(tr(f"刷新 {stats.watch_points} 个跟踪点 · {stats.last_refresh}", f"refreshed {stats.watch_points} watches · {stats.last_refresh}"))
    return "  ·  ".join(parts[:limit])


def mutate_status(store: Store, item_id: str, status: str, note: str) -> None:
    with store.locked():
        data = store.load(force=True)
        for raw in data.get("items", []):
            if raw.get("id") == item_id:
                raw["status"] = status
                raw.setdefault("history", []).append(
                    {"at": _now().strftime("%Y-%m-%d %H:%M"), "by": "tui", "note": note}
                )
                raw["changed_at"] = _now().strftime("%Y-%m-%d %H:%M")
                break
        store.save(data)


# 暂缓（s）提示里的快捷选项，同旧版菜单：1 两小时后、2 明天 9 点、3 三天后、4 下周一 9 点
_SNOOZE_CHOICES = {"1": "2h", "2": "明天 09:00", "3": "3d", "4": "下周一 09:00"}


_KIND_EN = {"跟进": "follow-up", "回复": "reply", "决定": "decide", "评审": "review", "执行": "execute"}


def kind_label(kind: str) -> str:
    """事项类型在数据里存中文（与旧版一致）；英文界面只在显示时翻译。"""
    return tr(kind, _KIND_EN.get(kind, kind))


def _paint_page(win) -> None:
    """Gives a window the theme's page color (the terminal's own). Windows that
    can't take a background (test doubles) are left as they are."""
    bkgd = getattr(win, "bkgd", None)
    if bkgd is not None:
        bkgd(" ", theme.THEME.base())


def _wrap(text: str, width: int, max_lines: int = 12) -> list[str]:
    """按显示列宽折行（CJK 不切半字），保留原文换行；超过 max_lines 时末行补「…」。"""
    width = max(width, 4)
    out: list[str] = []
    for para in html.unescape(str(text or "")).replace("\r", "").split("\n"):
        remaining = para.strip()
        if not remaining:
            continue
        while remaining:
            if len(out) >= max_lines:
                out[-1] = layout.truncate(out[-1] + "…", width)
                return out
            chunk = layout.truncate(remaining, width, ellipsis="")
            if not chunk:
                return out
            out.append(chunk)
            remaining = remaining[len(chunk):]
    return out


# ---- 把一大段文字拆成条目（12-02 反馈：右栏不要大块文字，分行分条更有条理） ----

_TABLE_RULE = re.compile(r"\|?(?:\s*:?-{3,}:?\s*\|)+")
_MD_MARKS = re.compile(r"\*\*|__|`|^#{1,6}\s+|^>\s*")
# 句末（。；！？）之后断开；行内编号「1) 2）（3）①」之前断开。
_SENTENCE_BREAK = re.compile(r"(?<=[。；;！？!?])\s*|\s*(?=(?<![\w.])(?:\d{1,2}[)）]|[（(]\d{1,2}[)）]|[①-⑩]))")


def _segments(text: str) -> list[str]:
    """一段说明 → 一条条短句：去 markdown 记号，表格行变「a · b」，按句号/分号/行内编号拆开。"""
    out: list[str] = []
    raw = html.unescape(str(text or "")).replace("\r", "")
    # 表格前面若紧跟说明文字（「…流转好了。 | 事项 | 状态 | |---|」），先在表头前断行
    raw = re.sub(r"(?<=[^\s|])[ \t]*(\|[^\n]*?\|[ \t]*\|?[ \t]*:?-{3,})", r"\n\1", raw)
    raw = _TABLE_RULE.sub("\n", raw)                 # 表格分隔行（含被压成一行的）
    raw = re.sub(r"\|\s*\|", "\n", raw)              # 压成一行的表格：行与行之间的「| |」
    lines: list[str] = []
    for line in raw.split("\n"):
        line = line.strip()
        if "|" in line:                               # 表格行：单元格用「 · 」连起来
            line = " · ".join(c.strip() for c in line.strip("|").split("|") if c.strip())
        lines.append(line)
    for line in lines:
        line = _MD_MARKS.sub("", line.strip()).lstrip("-*•· ").strip()
        for part in _SENTENCE_BREAK.split(line):
            part = (part or "").strip().lstrip("·• ").rstrip("。；;").strip()
            if part:
                out.append(part)
    return out


def _bullets(text: str, width: int, *, indent: int = 0, max_items: int = 6, max_lines: int = 2,
             attr: int = 0, more_attr: int | None = None) -> list[tuple[str, int]]:
    """`_segments()` 渲染成「· 条目」，续行悬挂缩进；条目太多时末尾写还剩几条。
    只有一条时不加圆点，读起来就是一句话。"""
    segs = _segments(text)
    if not segs:
        return []
    pad = " " * indent
    if len(segs) == 1:
        return [(pad + line, attr) for line in _wrap(segs[0], width - indent, max_lines + 1)]
    rows: list[tuple[str, int]] = []
    for seg in segs[:max_items]:
        for j, line in enumerate(_wrap(seg, width - indent - 2, max_lines)):
            rows.append((pad + ("· " if j == 0 else "  ") + line, attr))
    if len(segs) > max_items:
        rows.append((pad + tr(f"  …还有 {len(segs) - max_items} 条", f"  …{len(segs) - max_items} more"), attr if more_attr is None else more_attr))
    return rows


_ACTION_HEADS = {"reply": tr("回复", "reply"), "run": tr("派 agent", "run agent"), "note": tr("记一笔", "note"), "next": tr("下一步改为", "set next step to")}
_ACTION_INLINE = {"status": tr("状态改为", "set status to"), "snooze": tr("暂缓至", "snooze until"), "priority": tr("优先级改为", "set priority to"), "due": tr("截止日改为", "set due date to")}


def _action_rows(actions: Any, width: int, indent: int, attr: int) -> list[tuple[str, int]]:
    """「将执行」逐个动作分行：短动作一行（▸ 状态改为 done），长文本动作一个标题行 + 分条正文。"""
    rows: list[tuple[str, int]] = []
    pad = " " * indent
    for action in actions or []:
        if not isinstance(action, dict):
            continue
        atype = str(action.get("type") or "")
        text = str(action.get("text") or action.get("to") or "").strip()
        if atype in _ACTION_INLINE or atype not in _ACTION_HEADS:
            head = _ACTION_INLINE.get(atype, atype)
            rows.append((layout.truncate(f"{pad}{theme.glyph('cursor')} {head} {text}".rstrip(), width), attr))
            continue
        rows.append((f"{pad}{theme.glyph('cursor')} {_ACTION_HEADS[atype]}", attr | curses.A_BOLD))
        rows.extend(_bullets(text, width, indent=indent + 2, max_items=8, max_lines=2, attr=attr))
    return rows


def _priority_attr(priority: str) -> int:
    if priority == "P0":
        return theme.THEME.attr("error", bold=True) if not theme.THEME.mono else curses.A_BOLD
    if priority == "P2":
        return theme.THEME.attr(dim=True)
    return 0


def _tag_attr(tag: str) -> int:
    if theme.THEME.mono:
        # v6：状态是文字本身（新报告/执行中/对方回了…），只用粗细和灰度分轻重
        if tag in ("failed", "new_report", "replied", "pending_confirm"):
            return curses.A_BOLD
        return theme.THEME.attr(dim=True)
    return {
        "running": theme.THEME.attr("accent"),
        "failed": theme.THEME.attr("error", bold=True),
        "new_report": theme.THEME.attr("success", bold=True),
        "waiting": theme.THEME.attr(dim=True),
        "replied": theme.THEME.attr("warning", bold=True),
        "pending_confirm": theme.THEME.attr("warning", bold=True),
    }.get(tag, 0)


def _tag_label(vm: RowVM, now: float | None = None) -> str:
    """`vm.tag_label` with the 执行中 tag's braille spinner advanced to the
    current frame — the view-model is built once per reload, the spinner has to
    move every 150ms."""
    if vm.tag == "running":
        return tr(f"{anim.spinner(now, vm.run.model if vm.run else None)} 执行中", f"{anim.spinner(now, vm.run.model if vm.run else None)} running")
    return vm.tag_label


def _SECTION_ATTR() -> int:
    """`▍标题` section heading inside the detail/report panes — accent + bold,
    so the panes read as sections rather than one undifferentiated block."""
    return theme.THEME.attr("accent", bold=True)


def _opt_text(opt: dict[str, Any]) -> str:
    """选项的完整说法：normalize() 把标题截到 24 列、原文放在 detail；面板宽就用原文。"""
    return str(opt.get("detail") or opt.get("title") or "")


def options_for(vm: RowVM) -> list[dict[str, Any]]:
    """The options to offer for this item: what the agent generated
    (`dbox/agents/generate.py`, snapshotted into `RowVM.options`) and, only
    when it has never generated any, a single option synthesized from the
    item's own 下一步 so the panel is never empty — press `g` to replace it
    with a real generation."""
    if vm.options:
        return vm.options
    raw = [{"label": vm.item.next}] if vm.item.next else []
    return agent_options.normalize(raw)


# ---- screens ----


def _activity_line(stats: HeaderStats) -> str:
    return tr(f"今日 {stats.spark} {stats.actions_today} 动作 · {stats.decisions_today} 决策", f"today {stats.spark} {stats.actions_today} actions · {stats.decisions_today} decisions")


def _agent_line(stats: HeaderStats, now: float | None) -> str:
    line = tr(f"agent {anim.spinner(now)} {stats.running} 在跑", f"agent {anim.spinner(now)} {stats.running} running")
    if stats.run is not None:
        line += f"  run {stats.run.id} {anim.bar(stats.run_ratio, HEADER_BAR_WIDTH)}"
        line += f" {int(round(stats.run_ratio * 100))}%"
        if stats.run_elapsed:
            line += f" {stats.run_elapsed}"
    return line


def _pool_line(stats: HeaderStats) -> str:
    parts = []
    for name, available, total in stats.pools:
        parts.append(tr(f"{name} 未配置", f"{name} not configured") if total == 0 else
                     f"{name} {widgets.dots(available, total)} {available}/{total}")
    return tr("模型池 ", "model pool ") + "  ".join(parts)


def _channel_line(stats: HeaderStats) -> str:
    dot = theme.glyph("pool_on") if stats.notify_ok else theme.glyph("pool_off")
    state = stats.notify_via or (tr('已配置', 'configured') if stats.notify_ok else tr('未配置', 'not configured'))
    line = tr(f"Lark {dot} {state} · {stats.watch_points} 跟踪点", f"Lark {dot} {state} · {stats.watch_points} watches")
    line += tr(f" · 刷新 {stats.last_refresh}", f" · refreshed {stats.last_refresh}")
    if stats.countdown:
        line += f" {theme.glyph('refresh')} {stats.countdown}s"
    return line


def header_lines(stats: HeaderStats, now: float | None = None) -> tuple[tuple[str, str], ...]:
    """v6 status line as `((left, right),)`: what the agent is doing and what's
    waiting on you on the left, refresh time and clock on the right. Model
    pool / Lark / version / identity moved to `?` help (clig.dev: developer
    information is not shown by default)."""
    if stats.run is not None:
        agent = (tr(f"{anim.spinner(now, stats.run.model)} agent 在跑 {stats.running} · run {stats.run.id} "
                 f"{int(round(stats.run_ratio * 100))}%", f"{anim.spinner(now, stats.run.model)} agent running {stats.running} · run {stats.run.id} " f"{int(round(stats.run_ratio * 100))}%") + (f" {stats.run_elapsed}" if stats.run_elapsed else ""))
    else:
        agent = tr("agent 空闲", "agent idle")
    waiting = [tr(f"待确认 {stats.pending}", f"pending {stats.pending}") if stats.pending else "",
               tr(f"新报告 {stats.new_report}", f"new reports {stats.new_report}") if stats.new_report else "",
               tr(f"执行失败 {stats.failed}", f"failed {stats.failed}") if stats.failed else ""]
    if stats.hosted:
        agent = f"{_hosted_name(stats)} · " + tr(f"自 {stats.hosted} 起  ·  {agent}", f"since {stats.hosted}  ·  {agent}")
    left = "  ·  ".join(x for x in [agent, *waiting] if x)
    right = tr(f"刷新 {stats.last_refresh}  ·  {stats.clock}", f"refreshed {stats.last_refresh}  ·  {stats.clock}")
    return ((left, right),)


def _hosted_name(stats: HeaderStats) -> str:
    return tr("全权托管 B", "Full hosted") if stats.hosted_level == "full" else tr("托管中", "Hosted")


def about_lines(stats: HeaderStats) -> list[str]:
    """The developer-facing facts the v5 header used to show, for `?` help."""
    return [f"dbox v{__version__}", _pool_line(stats), _channel_line(stats),
            _activity_line(stats), tr(f"身份 {stats.identity}", f"identity {stats.identity}")]


def header_block(stats: HeaderStats, now: float | None = None) -> list[tuple[str, str]]:
    """The tall header's info block, as `(label, value)` rows beside the logo.
    Only things you act on — what the agent is doing, what waits on you, how
    fresh the data is; developer facts stay in `?` help."""
    if stats.run is not None:
        agent = (tr(f"{anim.spinner(now, stats.run.model)} 在跑 {stats.running} · run {stats.run.id} "
                 f"{anim.bar(stats.run_ratio, HEADER_BAR_WIDTH)} {int(round(stats.run_ratio * 100))}%", f"{anim.spinner(now, stats.run.model)} running {stats.running} · run {stats.run.id} " f"{anim.bar(stats.run_ratio, HEADER_BAR_WIDTH)} {int(round(stats.run_ratio * 100))}%")
                 + (f" {stats.run_elapsed}" if stats.run_elapsed else ""))
    else:
        agent = tr("空闲", "idle")
    waiting = "  ·  ".join(x for x in (
        tr(f"{theme.glyph('pending')} 待确认 {stats.pending}", f"{theme.glyph('pending')} pending {stats.pending}") if stats.pending else "",
        tr(f"{theme.glyph('new_report')} 新报告 {stats.new_report}", f"{theme.glyph('new_report')} new reports {stats.new_report}") if stats.new_report else "",
        tr(f"{theme.glyph('failed')} 执行失败 {stats.failed}", f"{theme.glyph('failed')} failed {stats.failed}") if stats.failed else "") if x) or tr("没有", "nothing")
    fresh = tr(f"刷新 {stats.last_refresh}", f"refreshed {stats.last_refresh}")
    if stats.countdown:
        fresh += tr(f"  ·  {theme.glyph('refresh')} {stats.countdown // 60} 分钟后再刷", f"  ·  {theme.glyph('refresh')} next refresh in {stats.countdown // 60} min")
    if stats.hosted:
        key = "B" if stats.hosted_level == "full" else "b"
        agent = f"{_hosted_name(stats)} · " + tr(f"自 {stats.hosted} 起（{key} 关闭）  ·  {agent}", f"since {stats.hosted} ({key} to stop)  ·  {agent}")
    return [("agent", agent), (tr("等你", "waits"), waiting),
            (tr("今日", "today"), tr(f"{stats.spark}  {stats.actions_today} 动作 · {stats.decisions_today} 决策", f"{stats.spark}  {stats.actions_today} actions · {stats.decisions_today} decisions")),
            (tr("数据", "data"), fresh)]


def draw_header(win, stats: HeaderStats, now: float | None = None) -> None:
    h, w = win.getmaxyx()
    if h <= 0 or w <= 0:
        return
    win.erase()
    logo = splash.LOGO
    logo_w = max((layout.display_width(ln) for ln in logo), default=0)
    if h >= len(logo) and w >= logo_w + 40:
        # 页头（12-02「上方还是应该有个很漂亮的 LOGO + 页头」）：黑白 logo + 右侧信息块
        for i, line in enumerate(logo):
            widgets.addstr(win, i, 0, line, curses.A_BOLD)
        x = logo_w + 3
        bw = w - x
        widgets.text_row(win, 0, x, bw, tr("决策箱  ·  轮到你的事，一件一件处理完", "Decision box  ·  the things waiting on you, one at a time"), stats.clock,
                         curses.A_BOLD, right_attr=theme.THEME.attr(dim=True))
        widgets.addstr(win, 1, x, "─" * max(bw, 0), theme.THEME.attr(dim=True))
        for i, (label, value) in enumerate(header_block(stats, now)[: h - 2]):
            widgets.addstr(win, 2 + i, x, layout.pad(label, 6), theme.THEME.attr(dim=True))
            attr = curses.A_BOLD if (label == tr("等你", "waits") and value != tr("没有", "nothing")) or value.startswith(tr("托管中", "Hosted")) else 0
            widgets.addstr(win, 2 + i, x + 7, layout.truncate(value, max(bw - 7, 0)), attr)
        return
    (left, right), = header_lines(stats, now)
    brand = "dbox  "
    widgets.addstr(win, 0, 0, layout.truncate(brand, w), curses.A_BOLD)
    bw = layout.display_width(brand)
    widgets.text_row(win, 0, bw, max(w - bw, 0), left, right,
                     curses.A_BOLD if stats.failed or stats.pending else 0,
                     right_attr=theme.THEME.attr(dim=True))


def draw_tabs(win, tab: str, counts: dict[str, int]) -> None:
    """分类：当前分类反白，其余灰；右边只留「? 帮助」——其余键在底栏。"""
    h, w = win.getmaxyx()
    if h <= 0 or w <= 0:
        return
    win.erase()
    gap = "   "
    x = 0
    for i, (key, label) in enumerate(TABS):
        text = label if key == "ended" else f"{label} {counts.get(key, 0)}"
        text = f" {text} "
        text_w = layout.display_width(text)
        if x + text_w > w:
            break
        attr = (curses.A_REVERSE | curses.A_BOLD) if key == tab else theme.THEME.attr(dim=True)
        widgets.addstr(win, 0, x, text, attr)
        x += text_w + (len(gap) if i < len(TABS) - 1 else 0)
    hint = tr("? 帮助", "? help")
    if w - x > layout.display_width(hint) + 2:
        widgets.addstr(win, 0, w - layout.display_width(hint) - 1, hint, theme.THEME.attr(dim=True))


TAG_COLUMN_WIDTH = 12
AGE_COLUMN_WIDTH = 3
AGE_COLUMN_MAX = 5


def _row_subtitle(vm: RowVM) -> str:
    """`来源 · 相关人 +n → 下一步 / 最新消息` — the dim second line of a list row
    (design-v5.md 列表行)."""
    head = vm.source
    who = vm.item.who or ""
    if who and who not in head:
        head += f" · {who}"
    extra = max(len(vm.item.watch) - 1, 0)
    if extra:
        head += f" +{extra}"
    tail = vm.item.next
    if not tail:
        msgs = latest_messages(vm.item, 1)
        tail = str(msgs[0].get("text") or "") if msgs else ""
    return tr(f"{head} → {tail or '暂无下一步'}", f"{head} → {tail or 'no next step'}")


def draw_list(win, vms: list[RowVM], sel: int, label: str, now: float | None = None,
              busy: dict[str, str] | None = None) -> None:
    """`busy` = App.busy: rows with a background call in flight show a spinner
    tag (「处理中」) so the user can move on and still see what is pending."""
    busy = busy or {}
    h, w = win.getmaxyx()
    if h < 2 or w < 2:
        return
    win.erase()
    title = f"{label} {min(sel + 1, len(vms))}/{len(vms)}" if vms else label
    widgets.draw_panel(win, title=title, title_right="↑↓ jk",
                       attr=theme.THEME.attr(dim=True), title_attr=theme.THEME.attr("accent"))
    iy, ix, ih, iw = widgets.inner_rect(win)
    if ih <= 0 or iw <= 0:
        return

    # 每项占 3 行：标题、副标题、一行留白（12-02 反馈「左栏间隔更明显，多留白」）；
    # 内容再左右各缩 1 列，不贴边框。
    stride = LIST_ROW_STRIDE if ih >= LIST_ROW_STRIDE * 3 else 2
    ix, iw = ix + 1, max(iw - 2, 1)
    visible = max((ih + (stride - 2)) // stride, 0)
    start = 0
    if visible and len(vms) > visible:
        start = max(0, min(sel - visible // 2, len(vms) - visible))
    window = vms[start:start + visible]
    # The age column is nominally 3 columns (design-v5.md), widened only as far
    # as the ages actually on screen need, so "120d" isn't truncated to "12…"
    # while a screenful of "7m"/"3h" still keeps the tag column where it is.
    age_w = min(AGE_COLUMN_MAX, max([AGE_COLUMN_WIDTH] + [layout.display_width(vm.age) for vm in window]))

    for row_i, vm in enumerate(window):
        y = iy + row_i * stride
        if y + 1 >= iy + ih:
            break
        selected = curses.A_REVERSE if start + row_i == sel else 0
        base = _priority_attr(vm.item.priority) | selected
        if selected and theme.THEME.mono:
            base = curses.A_REVERSE | curses.A_BOLD     # 选中行：整行反白，不带颜色
        tag_attr = (_tag_attr(vm.tag) | selected) if vm.tag else base
        if vm.item.id in busy:
            tag_attr = theme.THEME.attr("accent") | selected
        if vm.tag == "new_report" and not theme.THEME.mono:
            tag_attr = widgets.pulse_attr(tag_attr, now)
        unread_mark = theme.glyph("unread") if vm.item.unread else " "
        title = layout.truncate(vm.item.title, max(iw - TAG_COLUMN_WIDTH - age_w - 12, 4))
        left1 = f"{unread_mark}{vm.item.priority} {vm.item.id} {title}"
        widgets.list_row(
            win, y, ix, iw, left1,
            tag=(tr(f"{anim.spinner(now, 'claude')} 处理中", f"{anim.spinner(now, 'claude')} working") if vm.item.id in busy else _tag_label(vm, now)), age=vm.age,
            attr=base | (curses.A_BOLD if vm.item.unread else 0),
            tag_attr=tag_attr, age_attr=theme.THEME.attr(dim=True) | selected,
            tag_width=TAG_COLUMN_WIDTH, age_width=age_w,
        )
        widgets.addstr(win, y + 1, ix, layout.pad(_row_subtitle(vm), iw), base | curses.A_DIM)


LIST_ROW_STRIDE = 3

_EXPAND_HINT = tr("v 展开：背景 / 链接 / 处理记录", "v expand: background / links / history")
_STEP_LABELS = {
    "started": tr("启动 agent", "agent started"),
    "pool_exhausted": tr("模型池全部冷却中，未启动", "every model in the pool is cooling down; not started"),
    "finished": tr("执行结束", "run finished"),
}


def run_steps(run: Run | None, data_dir: Path | str | None = None) -> list[tuple[str, str, str]]:
    """`[(mark, time, label), …]` for the ▍agent 执行 step list, read from the
    run's own JSONL log written by `dbox/agents/runner.py`.

    Only lines in that log's shape (`{"event": …, "at": epoch}`) are used, so a
    log in some other format (e.g. a raw model stream) yields no steps rather
    than invented ones. A run still in flight gets a trailing `○ 等待结果`."""
    path = None
    if run is not None and run.log_path:
        path = Path(run.log_path).expanduser()
    elif run is not None and data_dir is not None:
        path = Path(data_dir).expanduser() / "runs" / f"{run.id}.jsonl"
    if run is None or path is None or not path.exists():
        return []

    steps: list[tuple[str, str, str]] = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        name = event.get("event") if isinstance(event, dict) else None
        if not name:
            continue
        at = event.get("at")
        stamp = datetime.fromtimestamp(at, _TZ).strftime("%H:%M:%S") if isinstance(at, (int, float)) else ""
        label = _STEP_LABELS.get(name, str(name))
        if name == "finished" and event.get("status"):
            label = tr(f"{label}（{event['status']}）", f"{label} ({event['status']})")
        steps.append((theme.glyph("done"), stamp, label))
    if run.status in db_mod.RUN_IN_FLIGHT:
        steps.append((theme.glyph("step_todo"), "", tr("等待结果", "waiting for the result")))
    return steps


def _situation(conn, vm: RowVM) -> str:
    """What the agent last said the item is stuck on; falls back to the item's
    own 背景 text when no generation has been recorded for it yet."""
    row = None if conn is None else conn.execute(
        "SELECT situation, summary FROM generations WHERE item_id = ? ORDER BY id DESC LIMIT 1",
        (vm.item.id,),
    ).fetchone()
    if row is not None and (row["situation"] or row["summary"]):
        return str(row["situation"] or row["summary"])
    return vm.item.context or ""


def _detail_lines(vm: RowVM, conn, width: int, now: float | None,
                  data_dir: Path | str | None, *, full_report: bool = False,
                  expanded: bool = False) -> list[tuple[str, int]]:
    """design-v5.md 详情面板 order: 标题 → 人/来源/跟踪 → agent 执行 →
    现在卡在哪 → 推荐动作 → 下一步 → 最新消息."""
    section = _SECTION_ATTR()
    dim = theme.THEME.attr(dim=True)
    lines: list[tuple[str, int]] = [
        (vm.item.title, curses.A_BOLD | (theme.THEME.attr("error") if vm.item.priority == "P0" else 0)),
    ]
    meta = " · ".join(p for p in (vm.item.who or "—", tr(f"来源 {vm.source}", f"source {vm.source}"),
                                  tr(f"跟踪 {tracking_label(vm.item)}", f"tracking {tracking_label(vm.item)}") if vm.item.watch else "") if p)
    lines.append((meta, dim))

    if vm.run is not None:
        lines.append(("", 0))
        lines.append((tr(f"{theme.glyph('section')}agent 执行", f"{theme.glyph('section')}agent run"), section))
        if vm.run.status in db_mod.RUN_IN_FLIGHT:
            head = tr(f"{anim.spinner(now, vm.run.model)} run {vm.run.id} {vm.run.instruction or '正在执行'}", f"{anim.spinner(now, vm.run.model)} run {vm.run.id} {vm.run.instruction or 'running'}")
            lines.append((head, theme.THEME.attr("accent")))
            ratio, elapsed = run_progress(conn, vm.run, _now()) if conn is not None else (0.0, "")
            steps = run_steps(vm.run, data_dir)
            done = sum(1 for mark, _, _ in steps if mark == theme.glyph("done"))
            # With no step actually logged the only entry is the trailing
            # 等待结果 placeholder — "步骤 0/1" would read as progress info it
            # doesn't have, so the counter only appears once a step was logged.
            tail = tr(f" 步骤 {done}/{len(steps)}", f" step {done}/{len(steps)}") if done else ""
            lines.append((f"{anim.bar(ratio, HEADER_BAR_WIDTH)} {int(round(ratio * 100))}%"
                          f" {elapsed}{tail}", dim))
        else:
            ok = vm.run.status == db_mod.RUN_DONE
            verb = tr("完成", "finished") if ok else tr("失败", "failed")
            mark = theme.glyph("done" if ok else "failed")
            tone = "success" if ok else "error"
            lines.append((f"{mark} run {vm.run.id} {verb} · {vm.run.model or '—'}",
                          theme.THEME.attr(tone, bold=True)))
        for mark, stamp, label in run_steps(vm.run, data_dir):
            lines.append((f"  {mark} {stamp} {label}".rstrip(), dim))
        if vm.run.status == db_mod.RUN_DONE and vm.run.report_json:
            # 报告结论直接放在这里，不用先知道有个 R 键才看得到（12-02 反馈「有新报告但不知道在哪看」）
            secs = dict(_report_sections(vm, vm.run))
            fresh = not vm.run.seen and not vm.run.consumed
            lines.append(("", 0))
            lines.append((tr(f"  {'● 新报告 · ' if fresh else ''}结论", f"  {'● new report · ' if fresh else ''}Conclusion"), theme.THEME.attr("success", bold=True)))
            lines.extend(_bullets(" ".join(x.lstrip("· ") for x in secs.get(tr("结论", "Conclusion"), [])), width,
                                  indent=2, max_items=4, max_lines=2))
            if full_report:
                # 决策面板里看完整报告（12-02 起没有单独的报告键，回车进来就是）
                for key in (tr("已做", "Done"), tr("发现", "Findings"), tr("建议", "Proposed"), tr("下一步", "Next")):
                    if secs.get(key):
                        lines.append((f"  {key}", theme.THEME.attr("success", bold=True)))
                        for entry in secs[key]:
                            lines.extend(_bullets(entry.lstrip("· "), width, indent=2, max_items=3, max_lines=3))
            else:
                counts = " · ".join(tr(f"{k} {len(secs[k])} 条", f"{k} {len(secs[k])}") for k in (tr("已做", "Done"), tr("发现", "Findings"), tr("建议", "Proposed"), tr("下一步", "Next")) if secs.get(k))
                lines.append((tr("  回车进决策面板看完整报告", "  Enter opens the full report in the decision panel") + (tr(f"（{counts}）", f" ({counts})") if counts else ""),
                              theme.THEME.attr("success")))
        if vm.run.status == db_mod.RUN_FAILED and vm.run.error:
            lines.append((tr(f"  上次失败：{vm.run.error}", f"  last failure: {vm.run.error}"), theme.THEME.attr("error")))
            lines.append((tr("  重跑：↵ 进决策，选「派 agent」的选项回车；R 看这次的报告", "  re-run: ↵ to decide, pick the run-agent option and press Enter"), dim))

    situation = _situation(conn, vm)
    if situation:
        lines.append(("", 0))
        lines.append((tr(f"{theme.glyph('section')}现在卡在哪", f"{theme.glyph('section')}Where it's stuck"), section))
        lines.extend(_bullets(situation, width, max_items=6, more_attr=dim))

    options = options_for(vm)
    if options:
        lines.append(("", 0))
        hint = tr("（执行前出的，回车按最新报告重新出）", "(made before the run; Enter regenerates from the latest report)") if vm.options_stale else tr("（数字直接预览，↵ 进入决策）", "(digits preview, ↵ opens the decision panel)")
        lines.append((tr(f"{theme.glyph('section')}推荐动作  {hint}", f"{theme.glyph('section')}Suggested actions  {hint}"), section))
        for i, opt in enumerate(options):
            marker = theme.glyph("cursor") if i == 0 else " "
            attr = theme.THEME.attr("warning", bold=True) if i == 0 else theme.THEME.attr("warning")
            body = _wrap(_opt_text(opt), width - 4, 3)
            for j, line in enumerate(body):
                lines.append(((f"{marker} {i + 1} " if j == 0 else "    ") + line, attr))
            for line in _wrap(str(opt.get("why") or ""), width - 4, 2):
                lines.append((f"    {line}", dim))

    if vm.item.next:
        lines.append(("", 0))
        lines.append((tr(f"{theme.glyph('section')}下一步", f"{theme.glyph('section')}Next step"), section))
        lines.extend(_bullets(vm.item.next, width, max_items=4, more_attr=dim))

    msgs = latest_messages(vm.item, 3)
    if msgs:
        lines.append(("", 0))
        lines.append((tr(f"{theme.glyph('section')}最新消息", f"{theme.glyph('section')}Latest messages"), section))
        for msg in msgs:
            stamp = str(msg.get("time") or "")[5:]
            who = str(msg.get("who") or "—")
            lines.append((f"{stamp}  {who}", theme.THEME.attr("magenta", bold=True)))
            lines.extend(_bullets(str(msg.get("text") or ""), width, indent=2, max_items=3,
                                  max_lines=1, attr=dim))
    if expanded:
        # v 展开（旧版同款）：背景 / 链接 / 处理记录
        if vm.item.context:
            lines.append(("", 0))
            lines.append((tr(f"{theme.glyph('section')}背景", f"{theme.glyph('section')}Background"), section))
            lines.extend(_bullets(vm.item.context, width, max_items=12, max_lines=3))
        if vm.item.links:
            lines.append(("", 0))
            lines.append((tr(f"{theme.glyph('section')}链接  （o 打开）", f"{theme.glyph('section')}Links  (o opens)"), section))
            lines.extend((f"· {layout.truncate(str(link), width - 2)}", 0) for link in vm.item.links[:10])
        if vm.item.history:
            lines.append(("", 0))
            lines.append((tr(f"{theme.glyph('section')}处理记录", f"{theme.glyph('section')}History"), section))
            for h in list(reversed(vm.item.history))[:20]:
                head = f"{str(h.get('at') or '')[5:]} {h.get('by') or ''} "
                for k, line in enumerate(_wrap(str(h.get("note") or ""), width - 12, 2)):
                    lines.append(((head if k == 0 else " " * 12) + line, dim if k else 0))
    return lines


# 要你处理的节（◆）：按标题认，中英两种写法都要认
_ACTIONABLE = ("推荐动作", "选一个动作", "对方回了", "按你写的",
               "Suggested actions", "Choose an action", "they replied", "from what you wrote")


def _timeline(lines: list[tuple[str, int]]) -> list[tuple[str, int]]:
    """v6 右栏（参考 Clack 的步骤时间线）：每节标题变成节点——要你处理的 ◆，
    信息 ◇——节内正文挂在一条竖线 │ 上，节与节之间也由竖线连着。
    标题行和元信息（第一节之前）原样保留。"""
    sec = theme.glyph("section")
    out: list[tuple[str, int]] = []
    started = False
    for text, attr in lines:
        if text.startswith(sec):
            title = text[len(sec):]
            node = "◆" if any(k in title for k in _ACTIONABLE) else "◇"
            out.append((f"{node} {title}", curses.A_BOLD))
            started = True
        elif not started:
            out.append((text, attr))
        elif text == "":
            out.append(("│", theme.THEME.attr(dim=True)))
        else:
            out.append((f"│ {text}", attr))
    if started:
        out.append(("└", theme.THEME.attr(dim=True)))
    return out


def draw_detail(win, vm: RowVM | None, conn=None, now: float | None = None,
                data_dir: Path | str | None = None, *, offset: int = 0, expanded: bool = False,
                focused: bool = False) -> int:
    """Returns the offset actually used (clamped), so j/k can't scroll past the end."""
    h, w = win.getmaxyx()
    if h < 2 or w < 2:
        return 0
    win.erase()
    if vm is None:
        widgets.draw_panel(win, title=tr("详情", "detail"), attr=theme.THEME.attr(dim=True), divider=True)
        return 0
    widgets.draw_panel(win, title=f"{vm.item.id} · {kind_label(vm.item.kind)} · {vm.item.priority}",
                       title_right=tr("j/k 滚动 · h 回列表", "j/k scroll · h back to list") if focused else "",
                       attr=theme.THEME.attr(dim=True), divider=True)
    iy, ix, ih, iw = widgets.inner_rect(win)
    if ih <= 0 or iw <= 0:
        return 0

    # The expand hint owns the last inner row (design-v5.md 详情面板 底部提示),
    # so the body only ever gets the rows above it.
    hint_room = 1 if ih > 4 else 0
    body_h = ih - hint_room
    lines = _timeline(_detail_lines(vm, conn, iw - 2, now, data_dir, expanded=expanded))
    offset = max(0, min(offset, max(len(lines) - body_h, 0)))
    for row_i, (text, attr) in enumerate(lines[offset:offset + body_h]):
        widgets.addstr(win, iy + row_i, ix, layout.truncate(text, iw), attr)
    if hint_room:
        hint = tr("v 收起", "v collapse") if expanded else _EXPAND_HINT
        if len(lines) > body_h and not focused:
            hint += tr("  ·  l 滚动", "  ·  l scroll")
        widgets.addstr(win, iy + ih - 1, ix, layout.truncate(hint, iw), theme.THEME.attr(dim=True))
    return offset


def draw_decision(win, vm: RowVM, sel: int = 0, now: float | None = None, *, generating: bool = False,
                  options: list[dict[str, Any]] | None = None, origin: str = "", busy: str = "",
                  offset: int = 0) -> int:
    """`options` overrides the item's stored option set (the App passes the
    actions it turned typed text into, with that text as `origin`); `busy`
    is what's running for this item right now, shown instead of the options."""
    h, w = win.getmaxyx()
    if h < 2 or w < 2:
        return
    win.erase()
    if generating and not busy:
        busy = tr("正在生成选项…", "Generating options…")
    right_title = anim.spinner(now) if (busy or (vm.run and vm.run.status in db_mod.RUN_IN_FLIGHT)) else ""
    widgets.draw_panel(win, title=f"{vm.item.id} · {kind_label(vm.item.kind)} · {vm.item.priority}", title_right=right_title,
                       attr=theme.THEME.attr(dim=True), divider=True)
    iy, ix, ih, iw = widgets.inner_rect(win)
    if ih <= 0 or iw <= 0:
        return

    if busy:
        # Something is in flight for this item (generation, execution, typed
        # text being turned into actions): show the spinner instead of the
        # options it is about to replace, so nobody picks a stale option one
        # keystroke before it changes.
        widgets.addstr(win, iy, ix, layout.truncate(f"{anim.spinner(now, 'claude')} {busy}", iw),
                       theme.THEME.attr("accent", bold=True))
        if ih > 1:
            hint = tr("agent 正在读这件事的最新进展", "the agent is reading the latest on this item") if generating else tr("完成后结果显示在底部状态行", "the result shows in the status line when done")
            widgets.addstr(win, iy + 1, ix, layout.truncate(hint, iw), theme.THEME.attr(dim=True))
        return

    options = options if options is not None else options_for(vm)
    sel = max(0, min(sel, len(options) - 1)) if options else 0
    dim = theme.THEME.attr(dim=True)
    # v6 选项区（参考 Clack 的单选）：◆ 节点 + 竖线，● 选中 / ○ 未选，选中项展开「将执行」
    bar = ("│", dim)
    rows: list[tuple[str, int]] = []
    head_title = tr(f"◆ 按你写的「{origin}」落成的动作", f"◆ Actions from what you wrote: “{origin}”") if origin else tr("◆ 选一个动作", "◆ Choose an action")
    for k, line in enumerate(_wrap(head_title, iw, 2)):
        rows.append((line if k == 0 else f"  {line}", curses.A_BOLD))
    rows.append((tr(f"│ {'回车执行 · c 丢掉 · Esc 先放着' if origin else '回车执行 · j/k 换 · Esc 返回'}", f"│ {'Enter runs · c drops · Esc keeps it' if origin else 'Enter runs · j/k switch · Esc back'}"), dim))
    rows.append(bar)
    for i, opt in enumerate(options):
        chosen = i == sel
        dot = "●" if chosen else "○"
        title_attr = (curses.A_REVERSE | curses.A_BOLD) if chosen else 0
        for j, line in enumerate(_wrap(_opt_text(opt), iw - 8, 3)):
            lead = f"│ {dot} {i + 1}  " if j == 0 else "│      "
            rows.append((lead + line, title_attr if j == 0 or chosen else 0))
        for line in _wrap(str(opt.get("why") or ""), iw - 8, 2):
            rows.append((f"│      {line}", dim))
        if chosen:
            acts = _action_rows(opt.get("actions"), iw - 2, 6, 0)
            rows.append(("│", dim))
            rows.append((tr("│      将执行", "│      Will do"), curses.A_BOLD))
            rows.extend((f"│{text[1:]}", attr) for text, attr in acts)
            if not acts:
                rows.append((tr("│        没有可执行的动作：按 i 自己写决定，或 g 重新出选项", "│        no actions: press i to write your decision, or g for new options"), dim))
        rows.append(bar)
    rows.append((tr("│ ○ 0  关闭此项", "│ ○ 0  Close this item"), dim))
    rows.append((tr("│      不发任何消息，可在「已结束」里按 t 恢复", "│      sends nothing; restore it from Closed with t"), dim))
    head = rows + [("└", dim)]

    # 下面接这件事的上下文（报告、卡在哪、消息），同样是时间线；PgDn/PgUp 翻
    context = _detail_lines(vm, None, iw - 2, now, None, full_report=True)[2:]
    skip = False
    ctx_rows: list[tuple[str, int]] = []
    for text, attr in context:
        if text.startswith(theme.glyph("section")):
            skip = "推荐动作" in text or "Suggested actions" in text
        if not skip:
            ctx_rows.append((text, attr))
    tail = _timeline(ctx_rows) if ctx_rows else []
    room = max(ih - len(head), 0)
    offset = max(0, min(offset, max(len(tail) - room, 0)))
    shown = head + tail[offset:offset + room]
    if len(tail) > room and room > 1:
        shown = shown[:ih - 1] + [(tr(f"  … ↓ 或触摸板往下看（{offset + room}/{len(tail)}）", f"  … ↓ or scroll for more ({offset + room}/{len(tail)})"), dim)]
    for row_i, (text, attr) in enumerate(shown[:ih]):
        widgets.addstr(win, iy + row_i, ix, layout.truncate(text, iw), attr)
    return offset


def _execution_summary(run: Run | None) -> str:
    if run is None:
        return tr("暂无执行记录", "no runs yet")
    parts = [tr(f"模型 {run.model}", f"model {run.model}") if run.model else tr("模型 —", "model —")]
    if run.started_at:
        parts.append(tr(f"开始 {run.started_at}", f"started {run.started_at}"))
    if run.finished_at:
        parts.append(tr(f"结束 {run.finished_at}", f"finished {run.finished_at}"))
    parts.append(tr(f"状态 {run.status}", f"status {run.status}"))
    if run.error:
        parts.append(tr(f"错误：{run.error}", f"error: {run.error}"))
    return " · ".join(parts)


def report_lines(vm: RowVM, run: Run | None, width: int) -> list[tuple[str, int, int]]:
    """The report body as `(text, x, attr)` rows, already wrapped to `width`."""
    rows: list[tuple[str, int, int]] = []
    for title, body in _report_sections(vm, run):
        rows.append((layout.truncate(f"▍{title}", width), 0, _SECTION_ATTR()))
        for line in body:
            for part in _wrap(line, width - 2, 40):
                rows.append((part, 2, 0))
        rows.append(("", 0, 0))
    return rows


def draw_report(win, vm: RowVM, run: Run | None, now: float | None = None, scroll: int = 0) -> int:
    """Draws the report from row `scroll` on; returns the scroll actually used
    (clamped), so the caller's j/k state can't run past either end."""
    h, w = win.getmaxyx()
    if h < 2 or w < 2:
        return 0
    win.erase()
    rows = report_lines(vm, run, w)
    page = max(h - 2, 1)
    scroll = max(0, min(scroll, max(len(rows) - page, 0)))
    pages = max(1, -(-len(rows) // page))
    crumb = [tr("轮到我", "My turn"), vm.item.id, tr(f"报告 run {run.id}", f"report run {run.id}") if run else tr("报告", "report")]
    right = tr(f"{scroll // page + 1}/{pages} 页", f"page {scroll // page + 1}/{pages}") + (tr("  j/k 空格 翻页", "  j/k space to page") if pages > 1 else "")
    widgets.breadcrumb(win, 0, 0, w, crumb, right=right, attr=theme.THEME.attr("accent", bold=True))
    for i, (text, x, attr) in enumerate(rows[scroll:scroll + page]):
        widgets.addstr(win, 2 + i, x, text, attr)
    return scroll


def _report_sections(vm: RowVM, run: Run | None) -> list[tuple[str, list[str]]]:
    """report_json（agent 执行报告）→ 结论 / 已做 / 发现 / 建议 / 下一步 / 执行过程。"""
    data: dict[str, Any] = {}
    if run is not None and run.report_json:
        try:
            parsed = json.loads(run.report_json)
            data = parsed if isinstance(parsed, dict) else {"summary": str(parsed)}
        except ValueError:
            data = {"summary": run.report_json}

    def as_list(value) -> list[str]:
        if not value:
            return []
        if isinstance(value, list):
            out = []
            for v in value:
                if isinstance(v, dict):
                    head = str(v.get("label") or v.get("title") or "")
                    why = str(v.get("why") or "")
                    out.append(f"· {head}" + (f" —— {why}" if why else ""))
                else:
                    out.append(f"· {v}")
            return out
        return [str(value)]

    sections = [(tr("结论", "Conclusion"), as_list(data.get("summary")) or [tr("暂无报告", "no report yet")])]
    for key, title in (("done", tr("已做", "Done")), ("findings", tr("发现", "Findings")), ("proposed", tr("建议", "Proposed")), ("next", tr("下一步", "Next"))):
        body = as_list(data.get(key))
        if body:
            sections.append((title, body))
    if not data:
        sections.append((tr("证据", "Evidence"), [vm.item.context or "—"]))
        sections.append((tr("建议", "Proposed"), [vm.item.next or "—"]))
    sections.append((tr("执行过程", "Execution"), [_execution_summary(run)]))
    return sections


def draw_splash(win, elapsed: float, now: float | None = None) -> None:
    splash.draw(win, elapsed, now)


class App:
    """Owns UI state (selection, tab, mode) and the key dispatch for the
    interactive loop; `run()` below wires it to a real curses screen."""

    def __init__(self, store: Store, conn, cfg: dict[str, Any] | None = None) -> None:
        self.store = store
        self.conn = conn
        self.cfg = cfg or {}
        self.tab = "todo"
        self.sel = 0
        self.mode = "list"
        self.decision_sel = 0
        self.filter_text = ""
        self.message = ""
        self.running = True
        self.rows: list[RowVM] = []
        self.stats = HeaderStats()
        self.ticker = ""
        # Item ids with an option generation in flight (see generate_options).
        # Written by worker threads, read by the draw path.
        self.generating: set[str] = set()
        # Item id -> what an engine call is doing for it (see `_in_background`).
        self.busy: dict[str, str] = {}
        # Item id -> {"text", "options"}: actions the engine made out of what
        # the user typed with `i`; shown instead of the stored options until
        # executed or dismissed with Esc.
        self.interpreted: dict[str, dict[str, Any]] = {}
        self._signature: tuple = ()
        # Item id -> generation of its latest `i` request. Esc / g bump it, so
        # an interpret call that answers after being abandoned is dropped
        # instead of resurrecting a decision the user threw away.
        self._interpret_gen: dict[str, int] = {}
        self.report_scroll = 0
        self.hosted_since = ""       # 托管模式开始时间；空 = 没在托管
        self.hosted_level = ""       # safe = b / full = B；空 = 没在托管
        self._hosted_epoch = 0       # 每次按 b 加一；启动时的状态查询晚到就作废
        self.summary_lines: list[str] = []
        self.focus = "list"          # h/l：j/k 移动列表，还是滚动右边详情
        self.detail_off = 0
        self.decision_off = 0
        self.expanded = False
        self._dirty = False
        # Results of finished background calls, oldest first. A list, not one
        # slot: two workers finishing between frames must not lose a message.
        self._worker_messages: list[str] = []
        self._wins: list = []
        self.reload()
        if engine_mod.enabled(self.cfg):
            threading.Thread(target=self._query_hosted, daemon=True).start()
        theme.THEME.setup(((self.cfg.get("ui") or {}).get("theme")) or None)

    def reload(self) -> None:
        """Rebuild everything derived from the store/db in one pass. The header
        stats and the ticker text are snapshotted here rather than recomputed
        per frame, so the 150ms animation tick doesn't re-query SQLite.

        The selection is anchored by item id, not by list position: a reload
        triggered by another process can insert/remove rows above the cursor,
        and an index that silently starts pointing at a different item would
        let Enter execute on the wrong one. If the item being decided on (or
        read) has left this tab, the panel closes instead of switching items."""
        anchor = None
        if self.rows:
            cur = self.current()
            anchor = cur.item.id if cur is not None else None
        self.rows = build_rows(self.store, self.conn)
        # Typed decisions waiting for confirmation live in agent.db (so they
        # survive quitting and show up in the legacy TUI / Lark too); entries
        # without a gid come from an engine that doesn't persist them.
        kept = {k: v for k, v in self.interpreted.items() if not v.get("gid")}
        pending = generate_mod.pending_interprets(self.conn) if self.conn is not None else {}
        self.interpreted = {**pending, **kept}
        self.rows = [replace(r, tag="pending_confirm", tag_label=tr(f"{theme.glyph('pending')} 待确认", f"{theme.glyph('pending')} pending"))
                     if r.item.id in self.interpreted and r.tag not in ("running",) else r
                     for r in self.rows]
        self.stats = collect_stats(self.rows, self.conn, self.cfg,
                                   self.store.load().get("last_refresh"))
        self.stats = replace(self.stats, hosted=(getattr(self, "hosted_since", "") or "")[5:16],
                             hosted_level=getattr(self, "hosted_level", "") or "")
        self.ticker = build_ticker(self.rows, self.conn, self.stats)
        self._signature = self._data_signature()
        if anchor is None:
            return
        rows = self.visible_rows()
        idx = next((i for i, r in enumerate(rows) if r.item.id == anchor), None)
        if idx is not None:
            self.sel = idx
        elif self.mode in ("decision", "report"):
            self.mode = "list"
            self.message = (tr(f"{anchor} 刚被别处改动，已不在「{dict(TABS).get(self.tab, self.tab)}」里，"
                            "已退出面板，没有执行任何动作", f"{anchor} changed elsewhere and left {dict(TABS).get(self.tab, self.tab)}; " "closed the panel without running anything"))

    def _data_signature(self) -> tuple:
        """Cheap fingerprint of everything another process may change under
        us: items.json's mtime and the runs table's newest row/status."""
        try:
            mtime = self.store.data_file.stat().st_mtime
        except OSError:
            mtime = None
        runs = None
        if self.conn is not None:
            try:
                runs = tuple(self.conn.execute(
                    "SELECT COUNT(*), MAX(id), SUM(status IN ('done','failed')), MAX(finished_at) FROM runs"
                ).fetchone())
            except Exception:  # noqa: BLE001 - a locked/odd db just means "no signal this tick"
                runs = None
        return (mtime, runs)

    _REAP_EVERY_S = 30.0

    def _reap_dead_runs(self) -> None:
        """A runner killed by its own timeout never writes its status back;
        without this its item says 执行中 until something else tidies up."""
        clock = time.monotonic()
        if self.conn is None or clock - getattr(self, "_last_reap", -1e9) < self._REAP_EVERY_S:
            return
        self._last_reap = clock
        try:
            db_mod.reap_dead_runs(self.conn)
        except sqlite3.OperationalError:
            pass  # locked or read-only: the next pass retries

    def maybe_reload(self) -> bool:
        """Reload when a background refresh, an agent run, the Lark bot or a
        second terminal changed the data. Called by `run()` on idle ticks."""
        self._reap_dead_runs()
        if self._data_signature() == self._signature:
            return False
        try:
            self.reload()
        except sqlite3.OperationalError as e:
            if "locked" not in str(e):
                raise
            return False  # a writer held the lock past the timeout; retry on the next idle tick
        return True

    def visible_rows(self) -> list[RowVM]:
        rows = rows_for_tab(self.rows, self.tab)
        if self.filter_text:
            needle = self.filter_text.lower()
            rows = [r for r in rows if needle in search_text(r.item)]
        return rows

    def current(self) -> RowVM | None:
        rows = self.visible_rows()
        if not rows:
            return None
        self.sel = max(0, min(self.sel, len(rows) - 1))
        return rows[self.sel]

    def draw(self, scr, now: float | None = None, clock_now: datetime | None = None) -> None:
        h, w = scr.getmaxyx()
        lo = layout.compute(w, h)
        _paint_page(scr)
        scr.erase()
        self._wins = []
        if lo.too_small:
            msg = tr("窗口太小", "window too small")
            widgets.addstr(scr, h // 2, max((w - layout.display_width(msg)) // 2, 0), msg)
            scr.noutrefresh()
            return

        # The counts stay as snapshotted by `reload()`; only clock, countdown
        # and run stopwatch are re-derived here, so a frame costs no queries.
        stats = self.stats.at(clock_now)
        draw_header(self._win(lo.header.h, lo.header.w, lo.header.y, lo.header.x), stats, now)
        draw_tabs(self._win(lo.tabs.h, lo.tabs.w, lo.tabs.y, lo.tabs.x), self.tab, stats.counts)

        vms = self.visible_rows()
        label = dict(TABS).get(self.tab, self.tab)
        draw_list(self._win(lo.left.h, lo.left.w, lo.left.y, lo.left.x), vms, self.sel, label, now, self.busy)

        cur = self.current()
        self._right_x = None if lo.right.empty else lo.right.x
        self._panel_rows = (lo.left.y, lo.left.y + lo.left.h)
        if not lo.right.empty:
            right_win = self._win(lo.right.h, lo.right.w, lo.right.y, lo.right.x)
            if self.mode == "decision" and cur is not None:
                pending = self.interpreted.get(cur.item.id)
                self.decision_off = draw_decision(right_win, cur, self.decision_sel, now,
                              generating=cur.item.id in self.generating,
                              options=pending["options"] if pending else None,
                              origin=pending["text"] if pending else "",
                              busy=self.busy.get(cur.item.id, ""),
                              offset=self.decision_off) or 0
            else:
                self.detail_off = draw_detail(right_win, cur, self.conn, now, self.store.data_dir,
                                              offset=self.detail_off, expanded=self.expanded,
                                              focused=self.focus == "detail")

        if lo.show_ticker:
            draw_ticker(self._win(lo.ticker.h, lo.ticker.w, lo.ticker.y, lo.ticker.x),
                        self.message or self.ticker, now)

        context = "decision" if self.mode == "decision" else "list"
        draw_keybar(self._win(lo.keybar.h, lo.keybar.w, lo.keybar.y, lo.keybar.x), context)
        # 子窗口是独立的 newwin：stdscr.refresh() 不会把它们画上屏，必须先刷父窗口、
        # 再逐个 noutrefresh，由 run() 统一 doupdate（否则只看到被 erase 的空白屏）。
        scr.noutrefresh()
        for win in self._wins:
            win.noutrefresh()

    _right_x: int | None = None
    _panel_rows: tuple[int, int] | None = None    # [top, bottom) of the list/detail panels

    def _win(self, h: int, w: int, y: int, x: int):
        win = curses.newwin(h, w, y, x)
        _paint_page(win)
        self._wins.append(win)
        return win

    def draw_report_fullscreen(self, scr, now: float | None = None) -> None:
        cur = self.current()
        if cur is None:
            return
        _paint_page(scr)
        self.report_scroll = draw_report(scr, cur, cur.run, now, self.report_scroll)

    def draw_splash(self, scr, elapsed: float, now: float | None = None) -> None:
        _paint_page(scr)
        draw_splash(scr, elapsed, now)

    # -- handlers (dispatched by name from keys._DISPATCH; see run()) --
    def open_decision(self) -> None:
        """回车：决策面板。agent 报告也在这里看（12-02 起不再单设报告键），打开即算看过。"""
        cur = self.current()
        if cur is not None:
            self.mode = "decision"
            self.decision_sel = 0
            self.decision_off = 0
            if cur.run is not None and not cur.run.seen and cur.run.report_json and self.conn is not None:
                self.conn.execute("UPDATE runs SET seen=1 WHERE id=?", (cur.run.id,))
                self.conn.commit()
            if (cur.options_stale and cur.item.id not in self.interpreted
                    and engine_mod.enabled(self.cfg) and cur.item.id not in self.busy):
                # 不把人关在转圈的面板里（12-02「这种时候键会卡住没作用」）：后台重出，留在列表
                if self._regenerate_in_place(cur.item.id):
                    self.mode = "list"
                    self.message = (tr(f"{cur.item.id} 的选项是执行前出的，agent 正在按最新报告重出"
                                    "（约半分钟），好了会提示；先处理别的", f"{cur.item.id} options predate the latest run; the agent is regenerating them " "(about half a minute); carry on, you'll be told"))

    def _regenerate_in_place(self, item_id: str) -> bool:
        """选项过时：留在决策面板里，转圈期间不让选旧选项，出好了直接换上。"""
        def work() -> str:
            reply = engine_mod.call(self.cfg, "suggest", {"item_id": item_id})
            return (tr(f"● {item_id} 已按最新报告重新出选项", f"● {item_id} options regenerated from the latest report") if reply.get("ok")
                    else tr(f"✗ {item_id} 重新出选项失败：{reply.get('message')}（旧选项仍可用，g 再试）", f"✗ {item_id} could not regenerate options: {reply.get('message')} (old options still work; g to retry)"))
        return self._in_background(item_id, tr("agent 正在按最新报告重新出选项…", "agent is regenerating options from the latest report…"), work)

    def open_report(self) -> None:
        cur = self.current()
        if cur is None:
            self.message = tr("没有可看的报告", "no report to show")
            return
        self._report_from = self.mode if self.mode in ("list", "decision") else "list"
        self.mode = "report"
        self.report_scroll = 0
        if cur.run is not None and not cur.run.seen and self.conn is not None:
            # 看过就不再算「新报告」；consumed（归档）另算，不在这里动。
            self.conn.execute("UPDATE runs SET seen=1 WHERE id=?", (cur.run.id,))
            self.conn.commit()

    def report_down(self) -> None:
        self.report_scroll += 1

    def report_up(self) -> None:
        self.report_scroll = max(self.report_scroll - 1, 0)

    def report_page(self) -> None:
        self.report_scroll += 20

    def back(self) -> None:
        """Esc：离开面板。写好的决定不会因此丢掉——它留着「★ 待确认」，要丢按 x。"""
        if self.mode == "summary":
            self.summary_lines = []
        self.mode = getattr(self, "_report_from", "list") if self.mode == "report" else "list"
        self._report_from = "list"
        self.reload()

    def discard_decision(self) -> None:
        """x：丢掉按你写的话落成的那组动作，回到 agent 出的选项。"""
        cur = self.current()
        if cur is None or cur.item.id not in self.interpreted:
            self.message = tr("这一项没有待确认的决定", "no pending decision on this item")
            return
        text = self.interpreted[cur.item.id].get("text") or ""
        self._cancel_interpret(cur.item.id)
        self.decision_sel = 0
        self.message = tr(f"已丢掉「{text[:20]}」，回到 agent 出的选项", f"Dropped “{text[:20]}”; back to the agent's options")
        self.reload()

    def mark_done(self, note: str = "") -> None:
        self._mutate(Status.DONE.value, tr("tui 标记完成", "tui marked done"), tr("标记完成", "marked done"), note)

    def mark_waiting(self, note: str = "") -> None:
        self._mutate(Status.WAITING.value, tr("tui 标记等对方", "tui marked waiting"), tr("标记等对方", "marked waiting"), note)

    def restore(self) -> None:
        self._mutate(Status.TODO.value, tr("tui 恢复为待处理", "tui back to my turn"), tr("恢复为待处理", "back to my turn"))

    def snooze(self, until: str = "") -> None:
        cur = self.current()
        if cur is None:
            return
        until = _SNOOZE_CHOICES.get(clean_input(until), clean_input(until))
        if engine_mod.enabled(self.cfg):
            if not until:
                self.message = tr("没有暂缓：要写暂缓到什么时候（如 明天 10:00、周五、3d）", "not snoozed: say until when (e.g. tomorrow 10:00, Friday, 3d)")
                return
            self._execute(cur.item.id, {"label": tr(f"暂缓到 {until}", f"snooze until {until}"),
                                        "actions": [{"type": "snooze", "text": until}]}, tr("暂缓", "snooze"))
            return
        self._mutate(Status.SNOOZED.value, tr("tui 标记暂缓", "tui snoozed") + (tr(f"（到 {until}）", f" (until {until})") if until else ""), tr("暂缓", "snooze"))

    def _mutate(self, status: str, note: str, label: str = "", remark: str = "") -> None:
        """改状态；`remark` 是 d/w 时顺手补的一句备注（旧版同款，可空）。"""
        cur = self.current()
        if cur is None:
            return
        remark = clean_input(remark)
        if engine_mod.enabled(self.cfg):
            actions = [{"type": "status", "to": status}] + ([{"type": "note", "text": remark}] if remark else [])
            self._execute(cur.item.id, {"label": label or note, "actions": actions}, label or note)
            return
        mutate_status(self.store, cur.item.id, status, note + (tr(f"：{remark}", f": {remark}") if remark else ""))
        self.reload()

    # -- 旧版的单键编辑（r m p e x o a），12-02 按旧版键位补齐 --

    def _edit(self, label: str, actions: list[dict[str, Any]]) -> None:
        cur = self.current()
        if cur is None:
            return
        if engine_mod.enabled(self.cfg):
            self._execute(cur.item.id, {"label": label, "actions": actions}, label)
            return
        from ..agents import execute as execute_mod
        try:
            execute_mod.run_option_actions(self.store, cur.item.id, {"title": label, "actions": actions},
                                           handlers={}, actor=execute_mod.ACTOR_USER)
            self.message = f"✓ {cur.item.id} {label}"
        except Exception as exc:  # noqa: BLE001
            self.message = tr(f"✗ {cur.item.id} 没有执行：{exc}", f"✗ {cur.item.id} not run: {exc}")
        self.reload()

    def reply(self, text: str = "") -> None:
        """r：写回复。不直接发——先放进决策面板给你看一眼，回车才发（发错了收不回）。"""
        text = clean_input(text)
        text = text.strip()
        cur = self.current()
        if not text or cur is None:
            return
        self.interpreted[cur.item.id] = {"text": tr(f"回复：{text}", f"Reply: {text}"), "options": agent_options.normalize(
            [{"label": tr(f"回复：{text}", f"Reply: {text}"), "actions": [{"type": "reply", "text": text}]}])}
        self.mode = "decision"
        self.decision_sel = 0
        self.message = tr(f"{cur.item.id} 回复已备好：看右边，回车发出，c 丢掉", f"{cur.item.id} reply is ready: check the right pane, Enter sends, c drops it")

    def set_next(self, text: str = "") -> None:
        text = clean_input(text)
        if text.strip():
            self._edit(tr(f"下一步 = {text.strip()}", f"next step = {text.strip()}"), [{"type": "next", "text": text.strip()}])

    def set_priority(self, text: str = "") -> None:
        text = clean_input(text)
        value = text.strip().upper()
        value = f"P{value}" if value in ("0", "1", "2", "3") else value
        if value in ("P0", "P1", "P2", "P3"):
            self._edit(tr(f"优先级 = {value}", f"priority = {value}"), [{"type": "priority", "to": value}])
        elif value:
            self.message = tr("优先级写 P0 / P1 / P2（或 0 / 1 / 2）", "priority: P0 / P1 / P2 (or 0 / 1 / 2)")

    def set_due(self, text: str = "") -> None:
        text = clean_input(text)
        value = text.strip()
        if re.fullmatch(r"\d{1,2}-\d{1,2}", value):
            mo, d = value.split("-")
            value = f"{_now().year}-{int(mo):02d}-{int(d):02d}"
        if value and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            self.message = tr("截止日写 12-05 或 2026-12-05", "due date: 12-05 or 2026-12-05")
            return
        if value:
            self._edit(tr(f"截止 = {value}", f"due = {value}"), [{"type": "due", "text": value}])

    def toggle_archive(self) -> None:
        cur = self.current()
        if cur is None:
            return
        if cur.item.status == Status.ARCHIVED.value:
            self._mutate(Status.TODO.value, tr("tui 从归档恢复", "tui restored from archive"), tr("从归档恢复", "restored from archive"))
        else:
            self._mutate(Status.ARCHIVED.value, tr("tui 归档", "tui archived"), tr("归档（x 可恢复）", "archived (x to restore)"))

    def open_links(self) -> None:
        cur = self.current()
        if cur is None:
            return
        urls = [m.group(0) for ln in cur.item.links or [] for m in [re.search(r"https?://\S+", str(ln))] if m]
        if not urls:
            self.message = tr("没有可打开的链接", "no links to open")
            return
        import subprocess
        import sys
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        for url in urls[:3]:
            subprocess.Popen([opener, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.message = tr(f"已在浏览器打开 {min(len(urls), 3)} 个链接", f"opened {min(len(urls), 3)} links in the browser") + (tr(f"（共 {len(urls)} 个）", f" ({len(urls)} in total)") if len(urls) > 3 else "")

    def add_item(self, title: str = "") -> None:
        title = clean_input(title)
        title = title.strip()
        if not title:
            return
        if engine_mod.enabled(self.cfg):
            def work() -> str:
                reply = engine_mod.call(self.cfg, "add", {"title": title}, timeout=60)
                return (tr(f"✓ {reply.get('message') or '已新建'}", f"✓ {reply.get('message') or 'created'}") if reply.get("ok")
                        else tr(f"✗ 没有新建：{reply.get('message')}", f"✗ not created: {reply.get('message')}"))
            self._in_background("+", tr("正在新建…", "Creating…"), work)
            return
        with self.store.locked():
            data = self.store.load(force=True)
            nums = [int(m.group(1)) for r in data.get("items", [])
                    for m in [re.fullmatch(r"D(\d+)", str(r.get("id")))] if m]
            new_id = f"D{max(nums, default=0) + 1:02d}"
            stamp = _now().strftime("%Y-%m-%d %H:%M")
            data.setdefault("items", []).append({
                "id": new_id, "title": title, "kind": "跟进", "priority": "P1", "status": "todo", "who": "",
                "due": None, "next": "", "context": "", "links": [], "watch": [], "created": stamp,
                "unread": False, "history": [{"at": stamp, "by": "tui", "note": tr("新建", "new")}]})
            self.store.save(data)
        self.message = tr(f"✓ 已新建 {new_id}", f"✓ created {new_id}")
        self.reload()

    # -- 导航（旧版：h/l 焦点、PgUp/PgDn 翻页、Home/End、[ ] 切分类、v 展开） --

    def focus_detail(self) -> None:
        self.focus = "detail"

    def focus_list(self) -> None:
        self.focus = "list"

    def toggle_expand(self) -> None:
        self.expanded = not self.expanded
        self.detail_off = 0

    def page_down(self) -> None:
        if self.focus == "detail":
            self.detail_off += 10
            return
        rows = self.visible_rows()
        if rows:
            self.sel = min(self.sel + 5, len(rows) - 1)

    def page_up(self) -> None:
        if self.focus == "detail":
            self.detail_off = max(self.detail_off - 10, 0)
            return
        self.sel = max(self.sel - 5, 0)

    def move_first(self) -> None:
        self.sel = 0
        self.detail_off = 0

    def move_last(self) -> None:
        self.sel = max(len(self.visible_rows()) - 1, 0)
        self.detail_off = 0

    def prev_tab(self) -> None:
        order = [key for key, _ in TABS]
        self.tab = order[(order.index(self.tab) - 1) % len(order)]
        self.sel = 0

    def decision_page_down(self) -> None:
        self.decision_off += 10

    def decision_page_up(self) -> None:
        self.decision_off = max(self.decision_off - 10, 0)

    # -- engine calls (`[engine] cmd`), always off the UI thread --

    def _in_background(self, item_id: str, label: str, fn) -> bool:
        """Runs `fn() -> message` in a worker; `self.busy` shows the spinner
        until it's done, then `poll_background` puts the message on screen."""
        if item_id in self.busy or item_id in self.generating:
            self.message = tr(f"{item_id} 还在{self.busy.get(item_id) or '生成选项'}，等它结束", f"{item_id} is still busy ({self.busy.get(item_id) or 'generating options'}); wait for it")
            return False
        self.busy[item_id] = label

        def work() -> None:
            try:
                message = fn()
            except Exception as exc:  # noqa: BLE001 - a worker crash must not kill the TUI
                what = label.split("：")[0].split("…")[0].removeprefix("正在")
                who = "" if item_id in ("*", "+") else f"{item_id} "
                message = tr(f"✗ {who}{what}没有完成：{exc}", f"✗ {who}{what} did not finish: {exc}")
            finally:
                self.busy.pop(item_id, None)
            if message:
                self._worker_messages.append(message)
            self._dirty = True

        threading.Thread(target=work, daemon=True).start()
        self.message = f"{item_id} {label}"
        return True

    def _execute(self, item_id: str, option: dict[str, Any], what: str, origin: str = "",
                 gid: int | None = None) -> None:
        def work() -> str:
            reply = engine_mod.call(self.cfg, "execute",
                                    {"item_id": item_id, "option": option, "origin": origin or None})
            if reply.get("ok"):
                self._consume_from_worker(gid)
                self.interpreted.pop(item_id, None)
                return f"✓ {item_id} {reply.get('message') or what}"
            return tr(f"✗ {item_id} 没有执行：{reply.get('message') or '执行引擎返回失败'}", f"✗ {item_id} not run: {reply.get('message') or 'the engine reported a failure'}")

        if self._in_background(item_id, tr(f"正在执行：{what}…", f"Running: {what}…"), work):
            self.mode = "list"

    def refresh(self) -> None:
        """r：立刻拉一次新消息/状态（后台跑，结果到了屏幕自己会更新）。"""
        if engine_mod.enabled(self.cfg):
            # 同步等刷新跑完（引擎里约 1 分钟），结果写明哪些等对方的回到了轮到我
            def work() -> str:
                reply = engine_mod.call(self.cfg, "refresh", {}, timeout=480)
                return ("↻ " + (reply.get("message") or tr("刷新完成", "refresh done"))) if reply.get("ok") \
                    else tr(f"✗ {reply.get('message') or '刷新失败'}", f"✗ {reply.get('message') or 'refresh failed'}")
            if self._in_background("*", tr("正在刷新：拉新消息、看等对方的有没有回…", "Refreshing (new messages, replies on waiting items)…"), work):
                self.message = tr("↻ 正在刷新：拉新消息、看等对方的有没有回（约 1 分钟，可以继续操作）", "↻ Refreshing: new messages and replies on waiting items (about a minute; keep working)")
            return
        import subprocess
        import sys
        subprocess.Popen([sys.executable, "-m", "dbox", "--data", str(self.store.data_dir), "refresh"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                         start_new_session=True)
        self.message = tr("↻ 已在后台刷新，有变化屏幕会自己更新", "↻ refreshing in the background; the screen updates when anything changes")

    def _cancel_interpret(self, item_id: str) -> None:
        entry = self.interpreted.pop(item_id, None)
        self._interpret_gen[item_id] = self._interpret_gen.get(item_id, 0) + 1
        if entry and entry.get("gid") and self.conn is not None:
            generate_mod.consume(self.conn, entry["gid"])

    def _consume_from_worker(self, gid: int | None) -> None:
        """Worker threads can't use `self.conn` (sqlite connections are per thread)."""
        if not gid:
            return
        conn = db_mod.connect(self.store.data_dir)
        try:
            generate_mod.consume(conn, gid)
        finally:
            conn.close()

    def current_options(self, cur: RowVM | None = None) -> list[dict[str, Any]]:
        cur = cur if cur is not None else self.current()
        if cur is None:
            return []
        pending = self.interpreted.get(cur.item.id)
        return pending["options"] if pending else options_for(cur)

    def move_up(self) -> None:
        if self.focus == "detail":
            self.detail_off = max(self.detail_off - 1, 0)
            return
        self.detail_off = 0
        if self.visible_rows():
            self.sel = max(self.sel - 1, 0)

    def move_down(self) -> None:
        if self.focus == "detail":
            self.detail_off += 1
            return
        self.detail_off = 0
        rows = self.visible_rows()
        if rows:
            self.sel = min(self.sel + 1, len(rows) - 1)

    def next_tab(self) -> None:
        order = [key for key, _ in TABS]
        self.tab = order[(order.index(self.tab) + 1) % len(order)]
        self.sel = 0

    def next_unread(self) -> None:
        rows = self.visible_rows()
        if not rows:
            return
        for offset in range(1, len(rows) + 1):
            idx = (self.sel + offset) % len(rows)
            if rows[idx].item.unread:
                self.sel = idx
                return

    def choose_option(self, index: int) -> None:
        """数字键：在列表里直接进入决策并选中第 n 项；在决策面板里切换选中项。"""
        cur = self.current()
        if cur is None:
            return
        if 0 <= index < len(self.current_options(cur)):
            self.mode = "decision"
            self.decision_sel = index

    def decision_up(self) -> None:
        """↑/k：内容已往下滚过就先滚回去，回到顶部后再往上换选项。"""
        if self._leave_busy_panel(down=False):
            return
        if self.decision_off > 0:
            self.decision_off = max(self.decision_off - DECISION_STEP, 0)
            return
        self.decision_sel = max(self.decision_sel - 1, 0)

    def decision_down(self) -> None:
        """↓/j：在选项间往下换；已经是最后一个选项，就继续往下滚看报告和消息（12-02 反馈
        「让用户用 ↓ 键或者触摸板滚动都可以，不要只能用 PgUp/PgDn」）。"""
        if self._leave_busy_panel(down=True):
            return
        cur = self.current()
        if cur is None:
            return
        last = max(len(self.current_options(cur)) - 1, 0)
        if self.decision_sel < last:
            self.decision_sel += 1
        else:
            self.decision_off += DECISION_STEP

    # -- 托管模式：b 只整理（记笔记、改状态、暂缓、派只读核实）；B 在此之上替你拍板并执行 --

    def _take_hosted(self, reply: dict) -> None:
        self.hosted_since = reply.get("since") or ("?" if reply.get("on") else "")
        self.hosted_level = (reply.get("level") or "safe") if reply.get("on") else ""

    def _query_hosted(self) -> None:
        epoch = self._hosted_epoch
        try:
            reply = engine_mod.call(self.cfg, "autopilot", {}, timeout=30)
        except Exception:  # noqa: BLE001 - 查不到就当没开，不影响使用
            return
        if epoch != self._hosted_epoch:
            return      # 查询期间用户已经按 b/B 切换过：以切换结果为准，不拿旧状态覆盖
        self._take_hosted(reply)
        self._dirty = True

    def toggle_hosted_full(self) -> None:
        self.toggle_hosted("full")

    def toggle_hosted(self, level: str = "safe") -> None:
        """按同一档的键 = 关闭；没托管 = 按这一档打开；开着另一档 = 换到这一档。"""
        if not engine_mod.enabled(self.cfg):
            self.message = tr("托管模式需要配置执行引擎（[engine] cmd）", "hosted mode needs an execution engine ([engine] cmd)")
            return
        current = (self.hosted_level or "safe") if self.hosted_since else ""
        turn_off = current == level
        payload = {"on": False} if turn_off else ({"on": True, "level": "full"} if level == "full" else {"on": True})
        self._hosted_epoch += 1

        def work() -> str:
            reply = engine_mod.call(self.cfg, "autopilot", payload, timeout=60)
            if not reply.get("ok"):
                return tr(f"✗ 托管没有切换：{reply.get('message')}", f"✗ hosted mode not switched: {reply.get('message')}")
            self._take_hosted(reply)
            if not reply.get("on") and reply.get("summary"):
                self.summary_lines = list(reply["summary"])
                self.mode = "summary"
            note = ""
            if level == "full" and reply.get("on") and reply.get("level") != "full":
                note = tr("（执行引擎不支持全权托管，开的是 b）", " (the engine has no full hosted mode; b is on)")
            return ("● " if reply.get("on") else "✓ ") + (reply.get("message") or "") + note

        if turn_off:
            busy = tr("正在关闭托管、汇总这段时间做了什么…", "Turning hosted mode off and summarising what happened…")
        elif level == "full":
            busy = tr("正在打开全权托管 B…", "Turning full hosted mode on…")
        else:
            busy = tr("正在打开托管…", "Turning hosted mode on…")
        self._in_background("~", busy, work)

    def _leave_busy_panel(self, down: bool) -> bool:
        """面板里这一项正在后台处理（只显示转圈）时，j/k/方向键直接回列表并移动。"""
        cur = self.current()
        if self.mode != "decision" or cur is None or cur.item.id not in self.busy:
            return False
        self.mode = "list"
        (self.move_down if down else self.move_up)()
        return True

    def wheel(self, down: bool, x: int | None = None, y: int | None = None) -> None:
        """触摸板/滚轮：指针在右栏就滚右栏，在左栏就移动列表；在页头、分类栏、
        底栏上滚什么都不动（12-02「鼠标或者触摸板不要滚动这块区域」）。"""
        if y is not None and self._panel_rows is not None and not (
                self._panel_rows[0] <= y < self._panel_rows[1]):
            return
        on_right = self._right_x is not None and x is not None and x >= self._right_x
        step = 3
        if self.mode == "decision" and (on_right or self._right_x is None):
            self.decision_off = max(self.decision_off + (step if down else -step), 0)
        elif self.mode == "report":
            self.report_scroll = max(self.report_scroll + (step if down else -step), 0)
        elif on_right:
            self.detail_off = max(self.detail_off + (step if down else -step), 0)
        elif self.mode == "list":
            (self.move_down if down else self.move_up)()

    def _handlers(self, raw_item: dict[str, Any]) -> dict[str, Any]:
        """执行选中项需要的外部动作处理器：reply 走已配置的通知通道；run 在后台起
        `dbox run <id>`（与 TUI 退出无关，日志进 runs/）。"""
        from ..notify import base as notify_base

        channels: list = []
        lark_cfg = self.cfg.get("lark", {})
        if lark_cfg.get("app_id") and lark_cfg.get("app_secret_cmd"):
            from ..lark import client as lark_client
            from ..notify import lark as notify_lark

            channels = notify_lark.channels_from_config(lark_client.LarkClient(self.cfg))
        handlers = dict(notify_base.handlers_for(raw_item, channels=channels))
        data_dir = str(self.store.data_dir)
        item_id = raw_item.get("id")

        def run_handler(action: dict[str, Any]) -> str:
            import subprocess
            import sys

            subprocess.Popen([sys.executable, "-m", "dbox", "--data", data_dir, "run", item_id],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             stdin=subprocess.DEVNULL, start_new_session=True)
            return tr(f"已派 agent：{action.get('text') or action.get('instruction') or ''}", f"agent dispatched: {action.get('text') or action.get('instruction') or ''}").rstrip("：")

        handlers["run"] = run_handler
        return handlers

    def confirm_option(self) -> None:
        """回车：执行决策面板里选中的选项。这是用户本人的明确选择，不再走自治策略。"""
        from ..agents import execute as execute_mod

        cur = self.current()
        if cur is None:
            return
        options = self.current_options(cur)
        if not options:
            self.message = tr("这一项还没有选项：按 g 让 agent 出选项，或按 i 自己输入", "no options yet: press g for agent options, or i to type your own")
            return
        opt = options[max(0, min(self.decision_sel, len(options) - 1))]
        if not opt.get("actions"):
            self.message = tr("这个选项没有可执行的动作：按 i 自己写决定，或按 g 重新出选项", "this option has no actions: press i to write your decision, or g for new options")
            return
        if engine_mod.enabled(self.cfg):
            pending = self.interpreted.get(cur.item.id)
            self._execute(cur.item.id, {"label": _opt_text(opt), "actions": opt["actions"]},
                          _opt_text(opt), origin=pending["text"] if pending else "",
                          gid=pending.get("gid") if pending else None)
            return
        raw = next((r for r in self.store.load(force=True).get("items", []) if r.get("id") == cur.item.id), None)
        if raw is None:
            self.message = tr(f"找不到 {cur.item.id}", f"{cur.item.id} not found")
            return
        try:
            results = execute_mod.run_option_actions(
                self.store, cur.item.id, opt, handlers=self._handlers(raw), actor=execute_mod.ACTOR_USER)
        except Exception as exc:  # noqa: BLE001 - 任何失败都要留在屏幕上，而不是静默
            self.message = tr(f"✗ {cur.item.id} 没有执行：{exc}", f"✗ {cur.item.id} not run: {exc}")
            return
        done = "；".join(r for r in results if r) or _opt_text(opt)
        self.message = tr(f"✓ {cur.item.id} 已执行：{done}", f"✓ {cur.item.id} done: {done}")
        self.mode = "list"
        self.reload()

    def close_item(self) -> None:
        """0：关闭此项（不发任何消息，可在「已结束」里找回后按 t 恢复）。"""
        cur = self.current()
        if cur is None:
            return
        if engine_mod.enabled(self.cfg):
            self._execute(cur.item.id, {"label": tr("关闭此项", "close this item"), "actions": [{"type": "status", "to": "done"}]},
                          tr("关闭此项（按 t 可恢复）", "close this item (t restores it)"))
            return
        mutate_status(self.store, cur.item.id, Status.DONE.value, tr("tui 0 关闭此项", "tui 0 close this item"))
        self.message = tr(f"✓ {cur.item.id} 已关闭", f"✓ {cur.item.id} closed")
        self.mode = "list"
        self.reload()

    # -- option generation (`g`) --

    def generate_options(self) -> None:
        """Asks the agent for this item's options, in a worker thread so the
        frame loop keeps animating; the decision panel shows its loading
        state for as long as the item is in `self.generating`."""
        cur = self.current()
        if cur is None:
            return
        item_id = cur.item.id
        if engine_mod.enabled(self.cfg):
            if item_id in self.busy:
                # Refused before cancelling anything: an `i` still running for
                # this item is not abandoned just because g was pressed too early.
                self.message = tr(f"{item_id} 还在{self.busy[item_id]}，等它结束", f"{item_id} is still busy ({self.busy[item_id]}); wait for it")
                return
            self._cancel_interpret(item_id)

            def work() -> str:
                reply = engine_mod.call(self.cfg, "suggest", {"item_id": item_id})
                return (tr(f"● {item_id} {reply.get('message') or '新选项已就绪'}", f"● {item_id} {reply.get('message') or 'new options are ready'}") if reply.get("ok")
                        else tr(f"✗ {item_id} 生成失败：{reply.get('message')}", f"✗ {item_id} option generation failed: {reply.get('message')}"))

            if self._in_background(item_id, tr("正在生成选项…", "Generating options…"), work):
                self.mode = "list"
                self.decision_sel = 0
                self.message = tr(f"{item_id} 正在生成选项，先处理别的，好了会提示", f"{item_id} is generating options; carry on, you'll be told when it's ready")
            return
        if item_id in self.generating:
            self.message = tr(f"{item_id} 正在生成选项…", f"{item_id} generating options…")
            return
        self.generating.add(item_id)
        self.mode = "decision"
        self.decision_sel = 0
        self.message = tr(f"{item_id} 正在生成选项…", f"{item_id} generating options…")
        threading.Thread(target=self._generate_worker, args=(item_id,), daemon=True).start()

    def _generate_worker(self, item_id: str) -> None:
        """Worker body. Opens its own sqlite connection: `self.conn` belongs
        to the thread that created it, and the generation writes a row."""
        message = ""
        try:
            raw = next((r for r in self.store.load(force=True).get("items", [])
                        if r.get("id") == item_id), None)
            if raw is None:
                message = tr(f"事项 {item_id} 不存在", f"item {item_id} does not exist")
            else:
                conn = db_mod.connect(self.store.data_dir)
                try:
                    result = generate_mod.generate(conn, raw, data_dir=self.store.data_dir, config=self.cfg)
                finally:
                    conn.close()
                if result["status"] in ("ok", "cached"):
                    message = tr(f"{item_id} 有 {len(result['options'])} 个选项可选", f"{item_id} has {len(result['options'])} options")
                else:
                    message = tr(f"{item_id} 生成失败：{result.get('error') or result['status']}", f"{item_id} option generation failed: {result.get('error') or result['status']}")
        except Exception as exc:  # noqa: BLE001 - a worker crash must not kill the TUI
            message = tr(f"{item_id} 生成失败：{exc}", f"{item_id} option generation failed: {exc}")
        finally:
            self.generating.discard(item_id)
            if message:
                self._worker_messages.append(message)
            self._dirty = True

    def poll_background(self) -> bool:
        """Picks up whatever a finished worker left behind (new options are in
        the db, so the row snapshot has to be rebuilt). Returns whether
        anything was picked up; called once per frame by `run()`."""
        if not self._dirty:
            return False
        self._dirty = False
        self.reload()
        if self._worker_messages:
            done, self._worker_messages = self._worker_messages, []
            self.message = "  ·  ".join(done)
        return True

    def freeform(self, text: str = "") -> None:
        """i：自己写决定，执行引擎把它落成动作，回到决策面板等你回车确认。"""
        text = clean_input(text)
        text = text.strip()
        cur = self.current()
        if not text or cur is None:
            return
        if not engine_mod.enabled(self.cfg):
            self.message = tr("自己写决定需要配置执行引擎（[engine] cmd）；现在可以按 g 让 agent 出选项", "typing your own decision needs an execution engine ([engine] cmd); press g for agent options")
            return
        item_id = cur.item.id
        if item_id in self.busy or item_id in self.generating:
            # Refuse before touching the generation counter: bumping it here
            # would mark the call that is still running as abandoned.
            self.message = tr(f"{item_id} 还在{self.busy.get(item_id) or '生成选项'}，等它结束", f"{item_id} is still busy ({self.busy.get(item_id) or 'generating options'}); wait for it")
            return
        gen = self._interpret_gen.get(item_id, 0) + 1
        self._interpret_gen[item_id] = gen

        def work() -> str:
            reply = engine_mod.call(self.cfg, "interpret", {"item_id": item_id, "text": text})
            gid = reply.get("gid") if reply.get("ok") else None
            if self._interpret_gen.get(item_id) != gen:
                self._consume_from_worker(gid)
                return tr(f"{item_id} 你已放弃「{text[:20]}」，迟到的结果已丢弃", f"{item_id} you dropped “{text[:20]}”; the late result was discarded")
            opts = agent_options.normalize(reply.get("options") or []) if reply.get("ok") else []
            if not reply.get("ok") or not any(o.get("actions") for o in opts):
                self._consume_from_worker(gid)
                return tr(f"✗ {item_id} 没能落成动作：{reply.get('message') or '换个说法再试'}", f"✗ {item_id} could not turn that into actions: {reply.get('message') or 'try wording it differently'}")
            if not gid:
                self.interpreted[item_id] = {"text": text, "options": opts}
            return tr(f"★ {item_id} 已按你写的落成动作，待你确认：选中它回车查看", f"★ {item_id} your decision is ready to confirm: select it and press Enter")

        # 不把人关在这一项里：回到列表接着处理别的，好了在状态行提示、行上标「待确认」
        if self._in_background(item_id, tr("正在把你写的落成动作…", "Turning what you wrote into actions…"), work):
            self.mode = "list"
            self.message = tr(f"{item_id} 正在把你写的落成动作，先处理别的，好了会提示", f"{item_id} is turning what you wrote into actions; carry on, you'll be told when it's ready")

    def search(self, text: str = "") -> None:
        self.filter_text = clean_input(text)
        self.sel = 0

    def help(self) -> None:
        self.mode = "help"

    def quit(self) -> None:
        self.running = False


def draw_ticker(win, text: str, now: float | None = None) -> None:
    """底部第一行：刚做了什么（✓/✗ 结果）或最近动静。v6 不再滚动、不再转圈——
    状态变化要告知，但不用动画抢注意力。"""
    h, w = win.getmaxyx()
    if h <= 0 or w <= 0:
        return
    win.erase()
    if not text:
        return
    result = text[:1] in ("✓", "✗", "★", "●", "↻")
    attr = curses.A_BOLD if text.startswith("✗") else (0 if result else theme.THEME.attr(dim=True))
    widgets.addstr(win, 0, 1, layout.truncate(text if result else tr(f"最近  {text}", f"recent  {text}"), max(w - 2, 0)), attr)


def draw_keybar(win, context: str) -> None:
    h, w = win.getmaxyx()
    if h <= 0 or w <= 0:
        return
    win.erase()
    x = 0
    key_attr = curses.A_BOLD
    label_attr = theme.THEME.attr(dim=True)
    for text, is_key in keys.keybar_segments(context, w):
        widgets.addstr(win, 0, x, text, key_attr if is_key else label_attr)
        x += layout.display_width(text)


_HELP_GROUPS = (
    (tr("常用", "Everyday"), ("open_decision", "confirm_option", "choose_option", "freeform", "reply", "close_item")),
    (tr("改状态", "Status"), ("mark_done", "mark_waiting", "snooze", "restore", "toggle_archive")),
    (tr("编辑", "Edit"), ("set_next", "set_priority", "set_due", "add_item", "open_links", "generate_options",
              "discard_decision")),
    (tr("查看与导航", "View and navigate"), ("next_tab", "search", "toggle_expand", "refresh", "toggle_hosted", "toggle_hosted_full", "help", "back", "quit")),
)


def draw_summary(win, lines: list[str]) -> None:
    """关闭托管时的汇总：托管期间 agent 做了什么、留给你什么。"""
    h, w = win.getmaxyx()
    if h <= 0 or w <= 0:
        return
    rows = [tr("托管期间 agent 做了什么    （回车或 Esc 返回；每件事的处理记录里有详情）", "What the agent did while hosted    (Enter or Esc to go back; details are in each item's history)"), ""] + list(lines)
    for i, line in enumerate(rows[: max(h - 2, 0)]):
        attr = curses.A_BOLD if i == 0 or (line and not line.startswith(" ")) else 0
        if line.startswith("  留给你"):
            attr = curses.A_BOLD
        widgets.addstr(win, i + 1, 2, layout.truncate(line, max(w - 4, 0)), attr)


def help_text(stats: HeaderStats | None = None) -> list[str]:
    """`?` 帮助：常用在前、按用途分组，附例子；大小写通用；最后是关于信息。"""
    by_handler: dict[str, keys.KeyBinding] = {}
    for b in keys.KEYS:
        by_handler.setdefault(b.handler, b)
    lines = [tr("dbox 帮助    字母键大小写通用（D 和 d 一样）    Esc 或 ? 返回", "dbox help    letters are case-insensitive (D == d)    Esc or ? to go back"), ""]
    for title, handlers in _HELP_GROUPS:
        lines.append(title)
        for h in handlers:
            b = by_handler.get(h)
            if b is not None:
                lines.append(f"  {b.keys:<6}{b.label}")
        lines.append("")
    lines += [tr("例子", "Examples"),
              tr("  回车 → 2 → 回车      打开决策面板，选第 2 个动作并执行", "  Enter → 2 → Enter     open the decision panel, pick action 2 and run it"),
              tr("  i 先回 Alice 说周五给  自己写一句决定，agent 落成动作后在「轮到我」里待确认", "  i tell Alice Friday   type your own decision; it waits in My turn as pending"),
              tr("  s 2                  暂缓到明天 9 点（1=2 小时后 3=三天后 4=下周一）", "  s 2                  snooze until tomorrow 9am (1=in 2h 3=in 3 days 4=next Monday)"),
              tr("  l j j h              焦点移到右边详情往下滚，再回列表", "  l j j h              move focus to the detail pane, scroll down, back to the list"),
              tr("  其他：j/k ↑↓ 移动，PgUp/PgDn 翻页，Home/End 首尾，[ ] 切分类", "  also: j/k ↑↓ move, PgUp/PgDn page, Home/End ends, [ ] switch tab"), ""]
    if stats is not None:
        lines += [tr("关于", "About")] + [f"  {x}" for x in about_lines(stats)]
    return lines


def draw_help(win, stats: HeaderStats | None = None) -> None:
    h, w = win.getmaxyx()
    if h <= 0 or w <= 0:
        return
    win.erase()
    for i, line in enumerate(help_text(stats)):
        if i + 1 >= h:
            break
        bold = line and not line.startswith(" ")
        widgets.addstr(win, i + 1, 2, layout.truncate(line, max(w - 4, 0)), curses.A_BOLD if bold else 0)


def _drain_escape(stdscr, restore_timeout: int) -> str:
    """The bytes that arrived right after an ESC, as text ("" = a lone Esc)."""
    out: list[str] = []
    stdscr.timeout(60)
    try:
        while len(out) < 65536:                     # 读到没有后续字节为止：一串滚轮可能上百字节
            nxt = stdscr.getch()
            if nxt == -1:
                break
            out.append(chr(nxt) if 0 <= nxt < 0x110000 else "")
    finally:
        stdscr.timeout(restore_timeout)
    return "".join(out)


_SGR_MOUSE = re.compile(r"\[<(\d+);(\d+);(\d+)[Mm]")


def parse_wheels(seq: str) -> list[tuple[bool, int, int]]:
    """Every wheel event in a burst of escape sequences (the leading ESC of the
    first one already consumed). Everything else in the burst is dropped."""
    events = []
    for part in ("\x1b" + seq).split("\x1b"):
        wheel = parse_wheel(part) if part else None
        if wheel is not None:
            events.append(wheel)
    return events


def parse_wheel(seq: str) -> tuple[bool, int, int] | None:
    """`(down, x, y)` for a wheel event in xterm SGR (`[<65;10;12M`) or X10
    (`[M` + 3 bytes) form, 0-based coordinates; None for anything else."""
    m = _SGR_MOUSE.match(seq)
    if m:
        b, x, y = int(m.group(1)), int(m.group(2)) - 1, int(m.group(3)) - 1
    elif seq.startswith("[M") and len(seq) >= 5:
        b, x, y = ord(seq[2]) - 32, ord(seq[3]) - 33, ord(seq[4]) - 33
    else:
        return None
    if b & 64 and (b & 3) in (0, 1):
        return (b & 3) == 1, x, y
    return None


def _decode_key(ch: int) -> str:
    if ch in (10, 13, curses.KEY_ENTER):
        return "\n"
    if ch == 9:
        return "\t"
    if ch == 27:
        return "\x1b"
    if ch == curses.KEY_UP:
        return "KEY_UP"
    if ch == curses.KEY_DOWN:
        return "KEY_DOWN"
    if ch == curses.KEY_NPAGE:
        return "KEY_NPAGE"
    named = {curses.KEY_PPAGE: "KEY_PPAGE", curses.KEY_HOME: "KEY_HOME", curses.KEY_END: "KEY_END",
             curses.KEY_LEFT: "KEY_LEFT", curses.KEY_RIGHT: "KEY_RIGHT", curses.KEY_BTAB: "KEY_BTAB"}
    if ch in named:
        return named[ch]
    if 0 <= ch < 256:
        return chr(ch)
    return ""


_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def clean_input(text: str) -> str:
    """去掉控制字符：终端转义序列的残片（ESC 等）绝不能写进事项（12-02 D01 的下一步被写成 \\x1b）。"""
    return _CONTROL_CHARS.sub("", text or "").strip()


def _prompt(stdscr, label: str, restore_timeout: int = -1) -> str:
    """读一行输入（搜索、写决定、回复、改下一步…）。回车确认，Esc 取消（返回 ""），
    退格删字。自己逐字读而不用 getstr：getstr 不认 Esc（12-02「按 ESC 还退不掉」），
    而且滚轮等转义序列会原样落进输入里。读时转阻塞，出去再把调用方的超时 armed 回去。"""
    h, w = stdscr.getmaxyx()
    y = max(h - 1, 0)
    lw = layout.display_width(label)
    room = max(w - lw - 1, 1)
    buf: list[str] = []
    stdscr.timeout(-1)
    curses.curs_set(1)
    try:
        while True:
            text = "".join(buf)
            shown = text
            while layout.display_width(shown) > room:      # 太长时只显示末尾
                shown = shown[1:]
            widgets.addstr(stdscr, y, 0, layout.pad(label + shown, max(w - 1, 0)))
            try:
                stdscr.move(y, min(lw + layout.display_width(shown), max(w - 1, 0)))
            except curses.error:
                pass
            try:
                ch = stdscr.get_wch()
            except curses.error:
                continue
            if ch in ("\n", "\r") or ch == curses.KEY_ENTER:
                return clean_input(text)
            if ch == "\x1b":
                if _drain_escape(stdscr, -1):
                    continue                                 # 滚轮/方向键等序列：忽略
                return ""                                    # 单独的 Esc：取消
            if ch in ("\x7f", "\b", curses.KEY_BACKSPACE):
                if buf:
                    buf.pop()
                continue
            if ch == "\x15":                                 # Ctrl-U 清空
                buf.clear()
                continue
            if isinstance(ch, str) and ch.isprintable():
                buf.append(ch)
            # 其余（KEY_MOUSE、方向键、功能键）忽略
    finally:
        curses.curs_set(0)
        stdscr.timeout(restore_timeout)


_SGR_MOUSE_ON = "\x1b[?1006h"
_SGR_MOUSE_OFF = "\x1b[?1006l"


def _term_write(seq: str) -> None:
    import sys
    try:
        if sys.stdout.isatty():
            sys.stdout.write(seq)
            sys.stdout.flush()
    except (OSError, ValueError):
        pass


DECISION_STEP = 3
_WHEEL_UP = getattr(curses, "BUTTON4_PRESSED", 0x80000)
_WHEEL_DOWN = getattr(curses, "BUTTON5_PRESSED", 0x200000)

# Handlers that read one line first; the label is shown on the bottom row.
PROMPTS: dict[str, str] = {
    "search": tr("搜索：", "Search: "),
    "freeform": tr("你的决定（回车交给 agent 落成动作）：", "Your decision (Enter hands it to the agent to turn into actions): "),
    "reply": tr("回复（回车后先给你看，再回车才发出）：", "Reply (shown to you first; Enter again to send): "),
    "snooze": tr("暂缓到（1=2小时后 2=明天9点 3=3天后 4=下周一9点，或写 12-05 / 明天 10:00）：", "Snooze until (1=in 2h 2=tomorrow 9am 3=in 3 days 4=next Monday 9am, or 12-05 / 3d): "),
    "mark_done": tr("完成：补一句备注（可空，直接回车）：", "Done: add a note (optional, Enter to skip): "),
    "mark_waiting": tr("等对方：补一句备注（可空，直接回车）：", "Waiting: add a note (optional, Enter to skip): "),
    "set_next": tr("下一步：", "Next step: "),
    "set_priority": tr("优先级（P0 / P1 / P2）：", "Priority (P0 / P1 / P2): "),
    "set_due": tr("截止日（12-05 / 2026-12-05）：", "Due date (12-05 / 2026-12-05): "),
    "add_item": tr("新事项标题：", "New item title: "),
}

# Even a static (DBOX_NO_ANIM=1) loop wakes this often to notice data another
# process wrote — the hourly refresh, a finished agent run, the Lark bot.
IDLE_POLL_MS = 3000


def loop_timeout(*, busy: bool = False) -> int:
    """`getch()` timeout for the main loop, in milliseconds.

    The 150ms tick drives the spinners, the ticker and the header clock. With
    `DBOX_NO_ANIM=1` every frame is static by design (design-v5.md: 「动画用独立
    150 ms 定时器，`DBOX_NO_ANIM=1` 关闭且关闭后空闲不重绘」), so the loop
    blocks on the key instead — an idle dbox then costs zero redraws, and the
    header still re-ticks off the real clock on the next keypress.

    `busy` is for the one case that isn't idle: a background worker (option
    generation) is running, and its result has to land on screen without the
    user pressing a key first. It ticks even under `DBOX_NO_ANIM=1`, and
    stops as soon as the worker is done."""
    return anim.PERIOD_MS if (anim.active() or busy) else -1


def mouse_capture(cfg: dict[str, Any] | None) -> bool:
    """Whether the TUI grabs the mouse itself. Off by default so on-screen text
    can be selected and copied; `ui.mouse = "wheel"` grabs the wheel instead."""
    value = ((cfg or {}).get("ui") or {}).get("mouse")
    return str(value).strip().lower() in ("wheel", "true", "1", "on")


def run(stdscr, store: Store, conn, cfg: dict[str, Any] | None = None) -> None:
    """Real interactive entry point (not exercised by `tools/shot.py`, which
    calls the draw methods directly instead). Wired to `dbox tui` in T8."""
    curses.curs_set(0)
    stdscr.keypad(True)
    # 默认不捕获鼠标：界面上的字能直接拖选复制（12-03）。滚轮交给终端——在全屏界面里
    # 终端（及按 docs/config.md 配好的 tmux）会把滚轮变成上下方向键，列表和面板照样能滚。
    # ui.mouse = "wheel" 才自己接滚轮（能按指针位置分栏滚动，代价是拖选要按住修饰键）。
    capture = mouse_capture(cfg)
    if capture:
        try:
            curses.mousemask(_WHEEL_UP | _WHEEL_DOWN)
            curses.mouseinterval(0)
            # 用 SGR 鼠标编码（坐标不设上限）：xterm 老编码超过 ~223 列就把坐标编成乱码，
            # curses 认不出、逐字节当按键派发——数字 0 关掉事项、m 弹出改下一步（12-02）。
            _term_write(_SGR_MOUSE_ON)
        except curses.error:
            pass   # 无真实终端（测试替身）或终端不支持鼠标：键盘照常可用
    timeout = loop_timeout()
    if timeout == -1:
        timeout = IDLE_POLL_MS
    stdscr.timeout(timeout)
    app = App(store, conn, cfg)
    need_draw = True
    try:
        _run_loop(stdscr, app, timeout, need_draw)
    finally:
        if capture:
            _term_write(_SGR_MOUSE_OFF)


def _run_loop(stdscr, app: "App", timeout: int, need_draw: bool) -> None:

    while app.running:
        if app.poll_background():
            need_draw = True
        busy = bool(app.generating or app.busy)
        # Only re-armed when it actually changes. A static loop wakes every
        # IDLE_POLL_MS only to look for data written by another process; it
        # redraws on those wake-ups only when something actually changed.
        wanted = loop_timeout(busy=busy)
        if wanted == -1:
            wanted = IDLE_POLL_MS
        if wanted != timeout:
            timeout = wanted
            stdscr.timeout(timeout)

        if need_draw or busy or anim.active():
            if app.mode == "report":
                stdscr.erase()
                app.draw_report_fullscreen(stdscr)
            elif app.mode == "help":
                stdscr.erase()
                draw_help(stdscr, app.stats.at())
            elif app.mode == "summary":
                stdscr.erase()
                draw_summary(stdscr, app.summary_lines)
            else:
                app.draw(stdscr)
            if app.mode in ("report", "help", "summary"):
                stdscr.refresh()
            else:
                curses.doupdate()
        need_draw = False

        ch = stdscr.getch()
        if ch == -1:
            need_draw = app.maybe_reload()
            continue
        need_draw = True
        if ch == 27:
            # ESC：单独按的是「返回」；后面紧跟着字符的是终端发来的转义序列（滚轮等）。
            # 把整串读完：认得出的滚轮照办，认不出的丢掉——否则序列里的 [ M a 会被
            # 当成「上一个分类 / 改下一步 / 新建」（12-02 触摸板一滚跳到「全部」）。
            seq = _drain_escape(stdscr, timeout)
            if seq:
                for down, mx, my in parse_wheels(seq):
                    app.wheel(down, mx, my)
                stdscr.clearok(True)
                continue
        if ch == curses.KEY_MOUSE:
            try:
                _, mx, _my, _, bstate = curses.getmouse()
            except curses.error:
                continue
            if bstate & (_WHEEL_UP | _WHEEL_DOWN):
                app.wheel(bool(bstate & _WHEEL_DOWN), mx, _my)
            # 终端可能已经自己把画面滚走了一截（页头被推出屏幕）：下一帧整屏重画
            stdscr.clearok(True)
            continue
        key = _decode_key(ch)
        context = "decision" if app.mode == "decision" else app.mode
        handler = keys.handler_for(context, key)
        if handler is None:
            continue
        if handler == "choose_option":
            app.choose_option(int(key) - 1)
        elif handler in PROMPTS:
            cur = app.current()
            if cur is None and handler not in ("search", "add_item"):
                continue
            label = PROMPTS[handler] if cur is None or handler in ("search", "add_item") \
                else f"{cur.item.id} {PROMPTS[handler]}"
            getattr(app, handler)(_prompt(stdscr, label, timeout))
        else:
            getattr(app, handler)()

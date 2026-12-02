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

import curses
import getpass
import html
import json
import re
import socket
import threading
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
    ("todo", "轮到我"),
    ("running", "执行中"),
    ("waiting", "等对方"),
    ("snoozed", "暂缓"),
    ("ended", "已结束"),
    ("all", "全部"),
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


def _watch_name(watch) -> str:
    return watch.extra.get("label") or WATCH_LABELS.get(watch.type, watch.type)


def _source_of(item: Item) -> str:
    if item.watch:
        return _watch_name(item.watch[0])
    if item.links:
        return item.links[0]
    return "手动添加"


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
        return "pending_confirm", f"{theme.glyph('pending')} 待确认"
    if run is not None:
        if run.status in db_mod.RUN_IN_FLIGHT:
            return "running", f"{theme.glyph('running')} 执行中"
        if run.status == db_mod.RUN_FAILED:
            return "failed", f"{theme.glyph('failed')} 执行失败"
        if run.status == db_mod.RUN_DONE and not run.consumed and not run.seen:
            return "new_report", f"{theme.glyph('new_report')} 新报告"
    if item.status == Status.WAITING.value:
        # 以前这里一律写「等你回」，读起来像在等你——实际是在等对方（12-02 反馈）
        if unanswered_reply(item) is not None:
            return "replied", f"{theme.glyph('reply')} 对方回了"
        return "waiting", "… 等对方"
    return "", ""


def build_rows(store: Store, conn, *, now: datetime | None = None) -> list[RowVM]:
    data = store.load()
    rows = []
    for raw in data.get("items", []):
        item = Item.from_dict(raw)
        run = _latest_run(conn, item.id)
        tag, label = _tag_of(item, run)
        rows.append(
            RowVM(
                item=item,
                tag=tag,
                tag_label=label,
                age=relative_age(item.changed_at or item.created, now),
                source=_source_of(item),
                run=run,
                options=[] if conn is None else generate_mod.latest_options(conn, item.id),
            )
        )
    return rows


def _back_to_me(row: RowVM) -> bool:
    """「等对方」的事项，对方回了你还没动、或有你写的决定待确认 → 显示在「轮到我」。"""
    return row.item.status == Status.WAITING.value and row.tag in ("replied", "pending_confirm")


def rows_for_tab(rows: list[RowVM], tab: str) -> list[RowVM]:
    if tab == "all":
        return rows
    if tab == "todo":
        return [r for r in rows if r.item.status == Status.TODO.value or _back_to_me(r)]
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
        notify_via="经执行引擎" if engine_mod.enabled(cfg) else "",
        watch_points=sum(len(r.item.watch) for r in rows),
        last_refresh=refreshed.strftime("%H:%M") if refreshed else "从未",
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
        verb = "完成" if row["status"] == db_mod.RUN_DONE else "执行失败"
        parts.append(f"run {row['id']} {verb} → {row['item_id']}")

    seen: list[tuple[str, str, str]] = []
    for vm in rows:
        for msg in latest_messages(vm.item, 1):
            who = str(msg.get("who") or "").strip()
            if who:
                seen.append((str(msg.get("time") or ""), who, vm.item.id))
    seen.sort(reverse=True)
    parts.extend(f"{who} 回复了 {item_id}" for _, who, item_id in seen[:3])

    if stats.watch_points:
        parts.append(f"刷新 {stats.watch_points} 个跟踪点 · {stats.last_refresh}")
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
        rows.append((pad + f"  …还有 {len(segs) - max_items} 条", attr if more_attr is None else more_attr))
    return rows


_ACTION_HEADS = {"reply": "回复", "run": "派 agent", "note": "记一笔", "next": "下一步改为"}
_ACTION_INLINE = {"status": "状态改为", "snooze": "暂缓至", "priority": "优先级改为", "due": "截止日改为"}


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
        return f"{anim.spinner(now)} 执行中"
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
    return f"今日 {stats.spark} {stats.actions_today} 动作 · {stats.decisions_today} 决策"


def _agent_line(stats: HeaderStats, now: float | None) -> str:
    line = f"agent {anim.spinner(now)} {stats.running} 在跑"
    if stats.run is not None:
        line += f"  run {stats.run.id} {anim.bar(stats.run_ratio, HEADER_BAR_WIDTH)}"
        line += f" {int(round(stats.run_ratio * 100))}%"
        if stats.run_elapsed:
            line += f" {stats.run_elapsed}"
    return line


def _pool_line(stats: HeaderStats) -> str:
    parts = []
    for name, available, total in stats.pools:
        parts.append(f"{name} 未配置" if total == 0 else
                     f"{name} {widgets.dots(available, total)} {available}/{total}")
    return "模型池 " + "  ".join(parts)


def _channel_line(stats: HeaderStats) -> str:
    dot = theme.glyph("pool_on") if stats.notify_ok else theme.glyph("pool_off")
    state = stats.notify_via or ('已配置' if stats.notify_ok else '未配置')
    line = f"Lark {dot} {state} · {stats.watch_points} 跟踪点"
    line += f" · 刷新 {stats.last_refresh}"
    if stats.countdown:
        line += f" {theme.glyph('refresh')} {stats.countdown}s"
    return line


def header_lines(stats: HeaderStats, now: float | None = None) -> tuple[tuple[str, str], ...]:
    """v6 status line as `((left, right),)`: what the agent is doing and what's
    waiting on you on the left, refresh time and clock on the right. Model
    pool / Lark / version / identity moved to `?` help (clig.dev: developer
    information is not shown by default)."""
    if stats.run is not None:
        agent = (f"{anim.spinner(now)} agent 在跑 {stats.running} · run {stats.run.id} "
                 f"{int(round(stats.run_ratio * 100))}%" + (f" {stats.run_elapsed}" if stats.run_elapsed else ""))
    else:
        agent = "agent 空闲"
    waiting = [f"待确认 {stats.pending}" if stats.pending else "",
               f"新报告 {stats.new_report}" if stats.new_report else "",
               f"执行失败 {stats.failed}" if stats.failed else ""]
    left = "  ·  ".join(x for x in [agent, *waiting] if x)
    right = f"刷新 {stats.last_refresh}  ·  {stats.clock}"
    return ((left, right),)


def about_lines(stats: HeaderStats) -> list[str]:
    """The developer-facing facts the v5 header used to show, for `?` help."""
    return [f"dbox v{__version__}", _pool_line(stats), _channel_line(stats),
            _activity_line(stats), f"身份 {stats.identity}"]


def header_block(stats: HeaderStats, now: float | None = None) -> list[tuple[str, str]]:
    """The tall header's info block, as `(label, value)` rows beside the logo.
    Only things you act on — what the agent is doing, what waits on you, how
    fresh the data is; developer facts stay in `?` help."""
    if stats.run is not None:
        agent = (f"{anim.spinner(now)} 在跑 {stats.running} · run {stats.run.id} "
                 f"{anim.bar(stats.run_ratio, HEADER_BAR_WIDTH)} {int(round(stats.run_ratio * 100))}%"
                 + (f" {stats.run_elapsed}" if stats.run_elapsed else ""))
    else:
        agent = "空闲"
    waiting = "  ·  ".join(x for x in (
        f"{theme.glyph('pending')} 待确认 {stats.pending}" if stats.pending else "",
        f"{theme.glyph('new_report')} 新报告 {stats.new_report}" if stats.new_report else "",
        f"{theme.glyph('failed')} 执行失败 {stats.failed}" if stats.failed else "") if x) or "没有"
    fresh = f"刷新 {stats.last_refresh}"
    if stats.countdown:
        fresh += f"  ·  {theme.glyph('refresh')} {stats.countdown // 60} 分钟后再刷"
    return [("agent", agent), ("等你", waiting),
            ("今日", f"{stats.spark}  {stats.actions_today} 动作 · {stats.decisions_today} 决策"),
            ("数据", fresh)]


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
        widgets.text_row(win, 0, x, bw, "决策箱  ·  轮到你的事，一件一件处理完", stats.clock,
                         curses.A_BOLD, right_attr=theme.THEME.attr(dim=True))
        widgets.addstr(win, 1, x, "─" * max(bw, 0), theme.THEME.attr(dim=True))
        for i, (label, value) in enumerate(header_block(stats, now)[: h - 2]):
            widgets.addstr(win, 2 + i, x, layout.pad(label, 6), theme.THEME.attr(dim=True))
            attr = curses.A_BOLD if label == "等你" and value != "没有" else 0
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
    hint = "? 帮助"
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
    return f"{head} → {tail or '暂无下一步'}"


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
            tag=(f"{anim.spinner(now)} 处理中" if vm.item.id in busy else _tag_label(vm, now)), age=vm.age,
            attr=base | (curses.A_BOLD if vm.item.unread else 0),
            tag_attr=tag_attr, age_attr=theme.THEME.attr(dim=True) | selected,
            tag_width=TAG_COLUMN_WIDTH, age_width=age_w,
        )
        widgets.addstr(win, y + 1, ix, layout.pad(_row_subtitle(vm), iw), base | curses.A_DIM)


LIST_ROW_STRIDE = 3

_EXPAND_HINT = "v 展开：背景 / 链接 / 处理记录"
_STEP_LABELS = {
    "started": "启动 agent",
    "pool_exhausted": "模型池全部冷却中，未启动",
    "finished": "执行结束",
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
            label = f"{label}（{event['status']}）"
        steps.append((theme.glyph("done"), stamp, label))
    if run.status in db_mod.RUN_IN_FLIGHT:
        steps.append((theme.glyph("step_todo"), "", "等待结果"))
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
    meta = " · ".join(p for p in (vm.item.who or "—", f"来源 {vm.source}",
                                  f"跟踪 {tracking_label(vm.item)}" if vm.item.watch else "") if p)
    lines.append((meta, dim))

    if vm.run is not None:
        lines.append(("", 0))
        lines.append((f"{theme.glyph('section')}agent 执行", section))
        if vm.run.status in db_mod.RUN_IN_FLIGHT:
            head = f"{anim.spinner(now)} run {vm.run.id} {vm.run.instruction or '正在执行'}"
            lines.append((head, theme.THEME.attr("accent")))
            ratio, elapsed = run_progress(conn, vm.run, _now()) if conn is not None else (0.0, "")
            steps = run_steps(vm.run, data_dir)
            done = sum(1 for mark, _, _ in steps if mark == theme.glyph("done"))
            # With no step actually logged the only entry is the trailing
            # 等待结果 placeholder — "步骤 0/1" would read as progress info it
            # doesn't have, so the counter only appears once a step was logged.
            tail = f" 步骤 {done}/{len(steps)}" if done else ""
            lines.append((f"{anim.bar(ratio, HEADER_BAR_WIDTH)} {int(round(ratio * 100))}%"
                          f" {elapsed}{tail}", dim))
        else:
            ok = vm.run.status == db_mod.RUN_DONE
            verb = "完成" if ok else "失败"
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
            lines.append((f"  {'● 新报告 · ' if fresh else ''}结论", theme.THEME.attr("success", bold=True)))
            lines.extend(_bullets(" ".join(x.lstrip("· ") for x in secs.get("结论", [])), width,
                                  indent=2, max_items=4, max_lines=2))
            if full_report:
                # 决策面板里看完整报告（12-02 起没有单独的报告键，回车进来就是）
                for key in ("已做", "发现", "建议", "下一步"):
                    if secs.get(key):
                        lines.append((f"  {key}", theme.THEME.attr("success", bold=True)))
                        for entry in secs[key]:
                            lines.extend(_bullets(entry.lstrip("· "), width, indent=2, max_items=3, max_lines=3))
            else:
                counts = " · ".join(f"{k} {len(secs[k])} 条" for k in ("已做", "发现", "建议", "下一步") if secs.get(k))
                lines.append(("  回车进决策面板看完整报告" + (f"（{counts}）" if counts else ""),
                              theme.THEME.attr("success")))
        if vm.run.status == db_mod.RUN_FAILED and vm.run.error:
            lines.append((f"  上次失败：{vm.run.error}", theme.THEME.attr("error")))
            lines.append(("  重跑：↵ 进决策，选「派 agent」的选项回车；R 看这次的报告", dim))

    situation = _situation(conn, vm)
    if situation:
        lines.append(("", 0))
        lines.append((f"{theme.glyph('section')}现在卡在哪", section))
        lines.extend(_bullets(situation, width, max_items=6, more_attr=dim))

    options = options_for(vm)
    if options:
        lines.append(("", 0))
        lines.append((f"{theme.glyph('section')}推荐动作  （数字直接预览，↵ 进入决策）", section))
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
        lines.append((f"{theme.glyph('section')}下一步", section))
        lines.extend(_bullets(vm.item.next, width, max_items=4, more_attr=dim))

    msgs = latest_messages(vm.item, 3)
    if msgs:
        lines.append(("", 0))
        lines.append((f"{theme.glyph('section')}最新消息", section))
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
            lines.append((f"{theme.glyph('section')}背景", section))
            lines.extend(_bullets(vm.item.context, width, max_items=12, max_lines=3))
        if vm.item.links:
            lines.append(("", 0))
            lines.append((f"{theme.glyph('section')}链接  （o 打开）", section))
            lines.extend((f"· {layout.truncate(str(link), width - 2)}", 0) for link in vm.item.links[:10])
        if vm.item.history:
            lines.append(("", 0))
            lines.append((f"{theme.glyph('section')}处理记录", section))
            for h in list(reversed(vm.item.history))[:20]:
                head = f"{str(h.get('at') or '')[5:]} {h.get('by') or ''} "
                for k, line in enumerate(_wrap(str(h.get("note") or ""), width - 12, 2)):
                    lines.append(((head if k == 0 else " " * 12) + line, dim if k else 0))
    return lines


_ACTIONABLE = ("推荐动作", "选一个动作", "对方回了", "按你写的")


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
        widgets.draw_panel(win, title="详情", attr=theme.THEME.attr(dim=True), divider=True)
        return 0
    widgets.draw_panel(win, title=f"{vm.item.id} · {vm.item.kind} · {vm.item.priority}",
                       title_right="j/k 滚动 · h 回列表" if focused else "",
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
        hint = "v 收起" if expanded else _EXPAND_HINT
        if len(lines) > body_h and not focused:
            hint += "  ·  l 滚动"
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
        busy = "正在生成选项…"
    right_title = anim.spinner(now) if (busy or (vm.run and vm.run.status in db_mod.RUN_IN_FLIGHT)) else ""
    widgets.draw_panel(win, title=f"{vm.item.id} · {vm.item.kind} · {vm.item.priority}", title_right=right_title,
                       attr=theme.THEME.attr(dim=True), divider=True)
    iy, ix, ih, iw = widgets.inner_rect(win)
    if ih <= 0 or iw <= 0:
        return

    if busy:
        # Something is in flight for this item (generation, execution, typed
        # text being turned into actions): show the spinner instead of the
        # options it is about to replace, so nobody picks a stale option one
        # keystroke before it changes.
        widgets.addstr(win, iy, ix, layout.truncate(f"{anim.spinner(now)} {busy}", iw),
                       theme.THEME.attr("accent", bold=True))
        if ih > 1:
            hint = "agent 正在读这件事的最新进展" if generating else "完成后结果显示在底部状态行"
            widgets.addstr(win, iy + 1, ix, layout.truncate(hint, iw), theme.THEME.attr(dim=True))
        return

    options = options if options is not None else options_for(vm)
    sel = max(0, min(sel, len(options) - 1)) if options else 0
    dim = theme.THEME.attr(dim=True)
    # v6 选项区（参考 Clack 的单选）：◆ 节点 + 竖线，● 选中 / ○ 未选，选中项展开「将执行」
    bar = ("│", dim)
    rows: list[tuple[str, int]] = []
    head_title = f"◆ 按你写的「{origin}」落成的动作" if origin else "◆ 选一个动作"
    for k, line in enumerate(_wrap(head_title, iw, 2)):
        rows.append((line if k == 0 else f"  {line}", curses.A_BOLD))
    rows.append((f"│ {'回车执行 · c 丢掉 · Esc 先放着' if origin else '回车执行 · j/k 换 · Esc 返回'}", dim))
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
            rows.append(("│      将执行", curses.A_BOLD))
            rows.extend((f"│{text[1:]}", attr) for text, attr in acts)
            if not acts:
                rows.append(("│        没有可执行的动作：按 i 自己写决定，或 g 重新出选项", dim))
        rows.append(bar)
    rows.append(("│ ○ 0  关闭此项", dim))
    rows.append(("│      不发任何消息，可在「已结束」里按 t 恢复", dim))
    head = rows + [("└", dim)]

    # 下面接这件事的上下文（报告、卡在哪、消息），同样是时间线；PgDn/PgUp 翻
    context = _detail_lines(vm, None, iw - 2, now, None, full_report=True)[2:]
    skip = False
    ctx_rows: list[tuple[str, int]] = []
    for text, attr in context:
        if text.startswith(theme.glyph("section")):
            skip = "推荐动作" in text
        if not skip:
            ctx_rows.append((text, attr))
    tail = _timeline(ctx_rows) if ctx_rows else []
    room = max(ih - len(head), 0)
    offset = max(0, min(offset, max(len(tail) - room, 0)))
    shown = head + tail[offset:offset + room]
    if len(tail) > room and room > 1:
        shown = shown[:ih - 1] + [(f"  … PgDn/PgUp 翻看下面（{offset + room}/{len(tail)}）", dim)]
    for row_i, (text, attr) in enumerate(shown[:ih]):
        widgets.addstr(win, iy + row_i, ix, layout.truncate(text, iw), attr)
    return offset


def _execution_summary(run: Run | None) -> str:
    if run is None:
        return "暂无执行记录"
    parts = [f"模型 {run.model}" if run.model else "模型 —"]
    if run.started_at:
        parts.append(f"开始 {run.started_at}")
    if run.finished_at:
        parts.append(f"结束 {run.finished_at}")
    parts.append(f"状态 {run.status}")
    if run.error:
        parts.append(f"错误：{run.error}")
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
    crumb = ["轮到我", vm.item.id, f"报告 run {run.id}" if run else "报告"]
    right = f"{scroll // page + 1}/{pages} 页" + ("  j/k 空格 翻页" if pages > 1 else "")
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

    sections = [("结论", as_list(data.get("summary")) or ["暂无报告"])]
    for key, title in (("done", "已做"), ("findings", "发现"), ("proposed", "建议"), ("next", "下一步")):
        body = as_list(data.get(key))
        if body:
            sections.append((title, body))
    if not data:
        sections.append(("证据", [vm.item.context or "—"]))
        sections.append(("建议", [vm.item.next or "—"]))
    sections.append(("执行过程", [_execution_summary(run)]))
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
        self.rows = [replace(r, tag="pending_confirm", tag_label=f"{theme.glyph('pending')} 待确认")
                     if r.item.id in self.interpreted and r.tag not in ("running",) else r
                     for r in self.rows]
        self.stats = collect_stats(self.rows, self.conn, self.cfg,
                                   self.store.load().get("last_refresh"))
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
            self.message = (f"{anchor} 刚被别处改动，已不在「{dict(TABS).get(self.tab, self.tab)}」里，"
                            "已退出面板，没有执行任何动作")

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

    def maybe_reload(self) -> bool:
        """Reload when a background refresh, an agent run, the Lark bot or a
        second terminal changed the data. Called by `run()` on idle ticks."""
        if self._data_signature() == self._signature:
            return False
        self.reload()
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
            msg = "窗口太小"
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

    def open_report(self) -> None:
        cur = self.current()
        if cur is None:
            self.message = "没有可看的报告"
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
        self.mode = getattr(self, "_report_from", "list") if self.mode == "report" else "list"
        self._report_from = "list"
        self.reload()

    def discard_decision(self) -> None:
        """x：丢掉按你写的话落成的那组动作，回到 agent 出的选项。"""
        cur = self.current()
        if cur is None or cur.item.id not in self.interpreted:
            self.message = "这一项没有待确认的决定"
            return
        text = self.interpreted[cur.item.id].get("text") or ""
        self._cancel_interpret(cur.item.id)
        self.decision_sel = 0
        self.message = f"已丢掉「{text[:20]}」，回到 agent 出的选项"
        self.reload()

    def mark_done(self, note: str = "") -> None:
        self._mutate(Status.DONE.value, "tui 标记完成", "标记完成", note)

    def mark_waiting(self, note: str = "") -> None:
        self._mutate(Status.WAITING.value, "tui 标记等对方", "标记等对方", note)

    def restore(self) -> None:
        self._mutate(Status.TODO.value, "tui 恢复为待处理", "恢复为待处理")

    def snooze(self, until: str = "") -> None:
        cur = self.current()
        if cur is None:
            return
        until = _SNOOZE_CHOICES.get(until.strip(), until.strip())
        if engine_mod.enabled(self.cfg):
            if not until:
                self.message = "没有暂缓：要写暂缓到什么时候（如 明天 10:00、周五、3d）"
                return
            self._execute(cur.item.id, {"label": f"暂缓到 {until}",
                                        "actions": [{"type": "snooze", "text": until}]}, "暂缓")
            return
        self._mutate(Status.SNOOZED.value, "tui 标记暂缓" + (f"（到 {until}）" if until else ""), "暂缓")

    def _mutate(self, status: str, note: str, label: str = "", remark: str = "") -> None:
        """改状态；`remark` 是 d/w 时顺手补的一句备注（旧版同款，可空）。"""
        cur = self.current()
        if cur is None:
            return
        remark = remark.strip()
        if engine_mod.enabled(self.cfg):
            actions = [{"type": "status", "to": status}] + ([{"type": "note", "text": remark}] if remark else [])
            self._execute(cur.item.id, {"label": label or note, "actions": actions}, label or note)
            return
        mutate_status(self.store, cur.item.id, status, note + (f"：{remark}" if remark else ""))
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
            self.message = f"✗ {cur.item.id} 没有执行：{exc}"
        self.reload()

    def reply(self, text: str = "") -> None:
        """r：写回复。不直接发——先放进决策面板给你看一眼，回车才发（发错了收不回）。"""
        text = text.strip()
        cur = self.current()
        if not text or cur is None:
            return
        self.interpreted[cur.item.id] = {"text": f"回复：{text}", "options": agent_options.normalize(
            [{"label": f"回复：{text}", "actions": [{"type": "reply", "text": text}]}])}
        self.mode = "decision"
        self.decision_sel = 0
        self.message = f"{cur.item.id} 回复已备好：看右边，回车发出，c 丢掉"

    def set_next(self, text: str = "") -> None:
        if text.strip():
            self._edit(f"下一步 = {text.strip()}", [{"type": "next", "text": text.strip()}])

    def set_priority(self, text: str = "") -> None:
        value = text.strip().upper()
        value = f"P{value}" if value in ("0", "1", "2", "3") else value
        if value in ("P0", "P1", "P2", "P3"):
            self._edit(f"优先级 = {value}", [{"type": "priority", "to": value}])
        elif value:
            self.message = "优先级写 P0 / P1 / P2（或 0 / 1 / 2）"

    def set_due(self, text: str = "") -> None:
        value = text.strip()
        if re.fullmatch(r"\d{1,2}-\d{1,2}", value):
            mo, d = value.split("-")
            value = f"{_now().year}-{int(mo):02d}-{int(d):02d}"
        if value and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            self.message = "截止日写 12-05 或 2026-12-05"
            return
        if value:
            self._edit(f"截止 = {value}", [{"type": "due", "text": value}])

    def toggle_archive(self) -> None:
        cur = self.current()
        if cur is None:
            return
        if cur.item.status == Status.ARCHIVED.value:
            self._mutate(Status.TODO.value, "tui 从归档恢复", "从归档恢复")
        else:
            self._mutate(Status.ARCHIVED.value, "tui 归档", "归档（x 可恢复）")

    def open_links(self) -> None:
        cur = self.current()
        if cur is None:
            return
        urls = [m.group(0) for ln in cur.item.links or [] for m in [re.search(r"https?://\S+", str(ln))] if m]
        if not urls:
            self.message = "没有可打开的链接"
            return
        import subprocess
        import sys
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        for url in urls[:3]:
            subprocess.Popen([opener, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.message = f"已在浏览器打开 {min(len(urls), 3)} 个链接" + (f"（共 {len(urls)} 个）" if len(urls) > 3 else "")

    def add_item(self, title: str = "") -> None:
        title = title.strip()
        if not title:
            return
        if engine_mod.enabled(self.cfg):
            def work() -> str:
                reply = engine_mod.call(self.cfg, "add", {"title": title}, timeout=60)
                return (f"✓ {reply.get('message') or '已新建'}" if reply.get("ok")
                        else f"✗ 没有新建：{reply.get('message')}")
            self._in_background("+", "正在新建…", work)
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
                "unread": False, "history": [{"at": stamp, "by": "tui", "note": "新建"}]})
            self.store.save(data)
        self.message = f"✓ 已新建 {new_id}"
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
            self.message = f"{item_id} 还在{self.busy.get(item_id) or '生成选项'}，等它结束"
            return False
        self.busy[item_id] = label

        def work() -> None:
            try:
                message = fn()
            except Exception as exc:  # noqa: BLE001 - a worker crash must not kill the TUI
                message = f"✗ {item_id} {label.rstrip('…')}失败：{exc}"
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
            return f"✗ {item_id} 没有执行：{reply.get('message') or '执行引擎返回失败'}"

        if self._in_background(item_id, f"正在执行：{what}…", work):
            self.mode = "list"

    def refresh(self) -> None:
        """r：立刻拉一次新消息/状态（后台跑，结果到了屏幕自己会更新）。"""
        if engine_mod.enabled(self.cfg):
            def work() -> str:
                reply = engine_mod.call(self.cfg, "refresh", {}, timeout=60)
                return ("↻ " + (reply.get("message") or "已开始刷新")) if reply.get("ok") \
                    else f"✗ 刷新没有开始：{reply.get('message')}"
            self._in_background("*", "正在刷新…", work)
            return
        import subprocess
        import sys
        subprocess.Popen([sys.executable, "-m", "dbox", "--data", str(self.store.data_dir), "refresh"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                         start_new_session=True)
        self.message = "↻ 已在后台刷新，有变化屏幕会自己更新"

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
        self.decision_sel = max(self.decision_sel - 1, 0)

    def decision_down(self) -> None:
        cur = self.current()
        if cur is not None:
            self.decision_sel = min(self.decision_sel + 1, max(len(self.current_options(cur)) - 1, 0))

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
            return f"已派 agent：{action.get('text') or action.get('instruction') or ''}".rstrip("：")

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
            self.message = "这一项还没有选项：按 g 让 agent 出选项，或按 i 自己输入"
            return
        opt = options[max(0, min(self.decision_sel, len(options) - 1))]
        if not opt.get("actions"):
            self.message = "这个选项没有可执行的动作：按 i 自己写决定，或按 g 重新出选项"
            return
        if engine_mod.enabled(self.cfg):
            pending = self.interpreted.get(cur.item.id)
            self._execute(cur.item.id, {"label": _opt_text(opt), "actions": opt["actions"]},
                          _opt_text(opt), origin=pending["text"] if pending else "",
                          gid=pending.get("gid") if pending else None)
            return
        raw = next((r for r in self.store.load(force=True).get("items", []) if r.get("id") == cur.item.id), None)
        if raw is None:
            self.message = f"找不到 {cur.item.id}"
            return
        try:
            results = execute_mod.run_option_actions(
                self.store, cur.item.id, opt, handlers=self._handlers(raw), actor=execute_mod.ACTOR_USER)
        except Exception as exc:  # noqa: BLE001 - 任何失败都要留在屏幕上，而不是静默
            self.message = f"✗ {cur.item.id} 没有执行：{exc}"
            return
        done = "；".join(r for r in results if r) or _opt_text(opt)
        self.message = f"✓ {cur.item.id} 已执行：{done}"
        self.mode = "list"
        self.reload()

    def close_item(self) -> None:
        """0：关闭此项（不发任何消息，可在「已结束」里找回后按 t 恢复）。"""
        cur = self.current()
        if cur is None:
            return
        if engine_mod.enabled(self.cfg):
            self._execute(cur.item.id, {"label": "关闭此项", "actions": [{"type": "status", "to": "done"}]},
                          "关闭此项（按 t 可恢复）")
            return
        mutate_status(self.store, cur.item.id, Status.DONE.value, "tui 0 关闭此项")
        self.message = f"✓ {cur.item.id} 已关闭"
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
                self.message = f"{item_id} 还在{self.busy[item_id]}，等它结束"
                return
            self._cancel_interpret(item_id)

            def work() -> str:
                reply = engine_mod.call(self.cfg, "suggest", {"item_id": item_id})
                return (f"● {item_id} {reply.get('message') or '新选项已就绪'}" if reply.get("ok")
                        else f"✗ {item_id} 生成失败：{reply.get('message')}")

            if self._in_background(item_id, "正在生成选项…", work):
                self.mode = "list"
                self.decision_sel = 0
                self.message = f"{item_id} 正在生成选项，先处理别的，好了会提示"
            return
        if item_id in self.generating:
            self.message = f"{item_id} 正在生成选项…"
            return
        self.generating.add(item_id)
        self.mode = "decision"
        self.decision_sel = 0
        self.message = f"{item_id} 正在生成选项…"
        threading.Thread(target=self._generate_worker, args=(item_id,), daemon=True).start()

    def _generate_worker(self, item_id: str) -> None:
        """Worker body. Opens its own sqlite connection: `self.conn` belongs
        to the thread that created it, and the generation writes a row."""
        message = ""
        try:
            raw = next((r for r in self.store.load(force=True).get("items", [])
                        if r.get("id") == item_id), None)
            if raw is None:
                message = f"事项 {item_id} 不存在"
            else:
                conn = db_mod.connect(self.store.data_dir)
                try:
                    result = generate_mod.generate(conn, raw, data_dir=self.store.data_dir, config=self.cfg)
                finally:
                    conn.close()
                if result["status"] in ("ok", "cached"):
                    message = f"{item_id} 有 {len(result['options'])} 个选项可选"
                else:
                    message = f"{item_id} 生成失败：{result.get('error') or result['status']}"
        except Exception as exc:  # noqa: BLE001 - a worker crash must not kill the TUI
            message = f"{item_id} 生成失败：{exc}"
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
        text = text.strip()
        cur = self.current()
        if not text or cur is None:
            return
        if not engine_mod.enabled(self.cfg):
            self.message = "自己写决定需要配置执行引擎（[engine] cmd）；现在可以按 g 让 agent 出选项"
            return
        item_id = cur.item.id
        if item_id in self.busy or item_id in self.generating:
            # Refuse before touching the generation counter: bumping it here
            # would mark the call that is still running as abandoned.
            self.message = f"{item_id} 还在{self.busy.get(item_id) or '生成选项'}，等它结束"
            return
        gen = self._interpret_gen.get(item_id, 0) + 1
        self._interpret_gen[item_id] = gen

        def work() -> str:
            reply = engine_mod.call(self.cfg, "interpret", {"item_id": item_id, "text": text})
            gid = reply.get("gid") if reply.get("ok") else None
            if self._interpret_gen.get(item_id) != gen:
                self._consume_from_worker(gid)
                return f"{item_id} 你已放弃「{text[:20]}」，迟到的结果已丢弃"
            opts = agent_options.normalize(reply.get("options") or []) if reply.get("ok") else []
            if not reply.get("ok") or not any(o.get("actions") for o in opts):
                self._consume_from_worker(gid)
                return f"✗ {item_id} 没能落成动作：{reply.get('message') or '换个说法再试'}"
            if not gid:
                self.interpreted[item_id] = {"text": text, "options": opts}
            return f"★ {item_id} 已按你写的落成动作，待你确认：选中它回车查看"

        # 不把人关在这一项里：回到列表接着处理别的，好了在状态行提示、行上标「待确认」
        if self._in_background(item_id, "正在把你写的落成动作…", work):
            self.mode = "list"
            self.message = f"{item_id} 正在把你写的落成动作，先处理别的，好了会提示"

    def search(self, text: str = "") -> None:
        self.filter_text = text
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
    widgets.addstr(win, 0, 1, layout.truncate(text if result else f"最近  {text}", max(w - 2, 0)), attr)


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
    ("常用", ("open_decision", "confirm_option", "choose_option", "freeform", "reply", "close_item")),
    ("改状态", ("mark_done", "mark_waiting", "snooze", "restore", "toggle_archive")),
    ("编辑", ("set_next", "set_priority", "set_due", "add_item", "open_links", "generate_options",
              "discard_decision")),
    ("查看与导航", ("next_tab", "search", "toggle_expand", "refresh", "help", "back", "quit")),
)


def help_text(stats: HeaderStats | None = None) -> list[str]:
    """`?` 帮助：常用在前、按用途分组，附例子；大小写通用；最后是关于信息。"""
    by_handler: dict[str, keys.KeyBinding] = {}
    for b in keys.KEYS:
        by_handler.setdefault(b.handler, b)
    lines = ["dbox 帮助    字母键大小写通用（D 和 d 一样）    Esc 或 ? 返回", ""]
    for title, handlers in _HELP_GROUPS:
        lines.append(title)
        for h in handlers:
            b = by_handler.get(h)
            if b is not None:
                lines.append(f"  {b.keys:<6}{b.label}")
        lines.append("")
    lines += ["例子",
              "  回车 → 2 → 回车      打开决策面板，选第 2 个动作并执行",
              "  i 先回 Alice 说周五给  自己写一句决定，agent 落成动作后在「轮到我」里待确认",
              "  s 2                  暂缓到明天 9 点（1=2 小时后 3=三天后 4=下周一）",
              "  l j j h              焦点移到右边详情往下滚，再回列表",
              "  其他：j/k ↑↓ 移动，PgUp/PgDn 翻页，Home/End 首尾，[ ] 切分类", ""]
    if stats is not None:
        lines += ["关于"] + [f"  {x}" for x in about_lines(stats)]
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


def _prompt(stdscr, label: str, restore_timeout: int = -1) -> str:
    """读一行输入（`/` 搜索、`i` 自己写决定）。

    `getstr()` 必须跑在**阻塞**窗口上：主循环平时给 stdscr armed 一个 150ms 的
    动画 tick 超时，带着它进 getstr，ncurses 会在半截输入上超时返回，剩下的字符
    回到主循环当命令派发——按 `/` 再打 `D01`，`0` 命中「关闭此项」把 D01 关掉了，
    而不是搜它（12-02 T17 pty 冒烟照出来的）。所以这里临时转阻塞，出去再把调用方
    当前的超时 armed 回去。"""
    h, w = stdscr.getmaxyx()
    y = max(h - 1, 0)
    widgets.addstr(stdscr, y, 0, layout.pad(label, w))
    stdscr.timeout(-1)
    curses.echo()
    curses.curs_set(1)
    try:
        raw = stdscr.getstr(y, layout.display_width(label), max(w - layout.display_width(label) - 1, 0))
    finally:
        curses.noecho()
        curses.curs_set(0)
        stdscr.timeout(restore_timeout)
    return raw.decode("utf-8", "ignore") if isinstance(raw, bytes) else str(raw)


# Handlers that read one line first; the label is shown on the bottom row.
PROMPTS: dict[str, str] = {
    "search": "搜索：",
    "freeform": "你的决定（回车交给 agent 落成动作）：",
    "reply": "回复（回车后先给你看，再回车才发出）：",
    "snooze": "暂缓到（1=2小时后 2=明天9点 3=3天后 4=下周一9点，或写 12-05 / 明天 10:00）：",
    "mark_done": "完成：补一句备注（可空，直接回车）：",
    "mark_waiting": "等对方：补一句备注（可空，直接回车）：",
    "set_next": "下一步：",
    "set_priority": "优先级（P0 / P1 / P2）：",
    "set_due": "截止日（12-05 / 2026-12-05）：",
    "add_item": "新事项标题：",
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


def run(stdscr, store: Store, conn, cfg: dict[str, Any] | None = None) -> None:
    """Real interactive entry point (not exercised by `tools/shot.py`, which
    calls the draw methods directly instead). Wired to `dbox tui` in T8."""
    curses.curs_set(0)
    stdscr.keypad(True)
    timeout = loop_timeout()
    if timeout == -1:
        timeout = IDLE_POLL_MS
    stdscr.timeout(timeout)
    app = App(store, conn, cfg)
    need_draw = True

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
                draw_help(stdscr)
            else:
                app.draw(stdscr)
            if app.mode in ("report", "help"):
                stdscr.refresh()
            else:
                curses.doupdate()
        need_draw = False

        ch = stdscr.getch()
        if ch == -1:
            need_draw = app.maybe_reload()
            continue
        need_draw = True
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

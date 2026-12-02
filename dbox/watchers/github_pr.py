"""GitHub PR watcher — `gh` CLI path and the reviewer's own login come from
config (`github.cli`, `github.user`); ported from legacy `check_gh_pr()`."""
from __future__ import annotations

import json
from typing import Any

from ..models import Watch
from . import base

_CLOSED_STATES = {"MERGED", "CLOSED"}


def key(watch: Watch) -> str:
    return f"{watch.extra.get('repo', '')}#{watch.extra.get('number', '')}"


def fetch(watch: Watch, config: dict[str, Any]) -> base.WatchState:
    repo = watch.extra.get("repo", "")
    number = watch.extra.get("number")
    gh_cfg = config.get("github") or {}
    gh_user, gh_cli = gh_cfg.get("user", ""), gh_cfg.get("cli", "gh")
    out, err = base.run_command([
        gh_cli, "pr", "view", str(number), "-R", repo, "--json",
        "state,isDraft,headRefOid,reviewDecision,reviews,mergedAt,title",
    ])
    if err:
        return base.WatchState(error=err)
    try:
        d = json.loads(out or "")
    except ValueError:
        return base.WatchState(error="gh 返回异常")
    mine = [
        r for r in d.get("reviews") or []
        if (r.get("author") or {}).get("login") == gh_user and r.get("state") not in ("DISMISSED", "PENDING")
    ]
    head = (d.get("headRefOid") or "")[:8]
    last_mine = (mine[-1].get("commit") or {}).get("oid", "")[:8] if mine else ""
    stale = d.get("state") == "OPEN" and last_mine != head
    summary = f"{d.get('state')}{' 草稿' if d.get('isDraft') else ''} 决定={d.get('reviewDecision') or '-'} 头={head}"
    if d.get("state") == "OPEN":
        summary += f" 你的评审={'对应当前提交' if not stale else ('落后于当前提交' if last_mine else '还没有')}"
    return base.WatchState(
        summary=summary,
        closed_hint=d.get("state") in _CLOSED_STATES,
        ball_in_my_court=stale and bool(watch.extra.get("review", False)),
        fingerprint=f"{d.get('state')}|{head}|{d.get('reviewDecision')}|{len(d.get('reviews') or [])}",
    )


base.register("gh_pr", key=key, fetch=fetch)

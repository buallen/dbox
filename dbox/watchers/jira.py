"""Jira watcher — base URL and credential-fetch commands come from config
(`jira.base_url`, `jira.user_cmd`, `jira.token_cmd`); ported from legacy
`check_jira()` / `jira_auth()`."""
from __future__ import annotations

import json
from typing import Any

from ..models import Watch
from . import base

_CLOSED_STATUSES = {"done", "released", "won't fix", "closed", "cancelled"}


def key(watch: Watch) -> str:
    return watch.extra.get("key", "")


def _auth(config: dict[str, Any]) -> tuple[str, str]:
    jira_cfg = config.get("jira") or {}
    user_cmd = jira_cfg.get("user_cmd", "secret JIRA_USER")
    token_cmd = jira_cfg.get("token_cmd", "secret JIRA_API_TOKEN")
    user_out, user_err = base.run_command(user_cmd.split())
    token_out, token_err = base.run_command(token_cmd.split())
    if user_err or token_err:
        return "", ""
    return (user_out or "").strip(), (token_out or "").strip()


def fetch(watch: Watch, config: dict[str, Any]) -> base.WatchState:
    issue_key = watch.extra.get("key", "")
    user, token = _auth(config)
    if not user:
        return base.WatchState(error="取不到 Jira 凭证（jira.user_cmd / jira.token_cmd）")
    base_url = (config.get("jira") or {}).get("base_url", "")
    out, err = base.run_command([
        "curl", "-s", "-m", "30", "-u", f"{user}:{token}",
        f"{base_url}/rest/api/3/issue/{issue_key}?fields=status,assignee,updated",
    ])
    if err:
        return base.WatchState(error=err)
    try:
        fields = json.loads(out or "")["fields"]
    except (ValueError, KeyError):
        return base.WatchState(error="Jira 返回异常")
    status = fields["status"]["name"]
    who = (fields.get("assignee") or {}).get("displayName") or "未指派"
    return base.WatchState(
        summary=f"{issue_key} {status}（{who}）",
        closed_hint=status.lower() in _CLOSED_STATUSES,
        fingerprint=f"{status}|{who}",
    )


base.register("jira", key=key, fetch=fetch)

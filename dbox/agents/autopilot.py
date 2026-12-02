"""One unattended round: refresh every watch, generate options for whatever
moved, run the recommended option on each item the autonomy policy allows,
and report the rest as "needs you".

`dbox autopilot --once` is the whole loop in one command — the thing a
launchd/systemd timer calls. The point is to keep the number of things the
user has to look at small: anything `dbox/policy.py` says is `auto` just
happens and shows up as an "agent 已做：…" line in the item's history;
anything it says is `ask` is marked pending on the item (the TUI's ★ 待确认
tag) and, when a notifier is configured, pushed as a Lark confirmation card.

Four buckets come back, and each item lands in exactly one:

- `auto` — the recommended option ran.
- `ask` — policy wants a human; the item is marked pending (and a card was
  pushed if a notifier was given). Already-pending items land here too,
  without being re-asked.
- `undecided` — nothing was proposed that *could* run: no options generated
  yet, a fallback option with no actions, or a reply with nowhere/no channel
  to send it. Not an error; it just needs a person.
- `errors` — an action was supposed to run and failed (a channel rejected
  the send, a handler is missing). One item failing never stops the round.

`--dry-run` plans the same round through the same `decide_option()` and
reports the same buckets, but runs no action, writes nothing to
`items.json`, and pushes no card.

It is *not* a no-op, on purpose: it still refreshes (read-only fetches) and
still generates options, which costs model calls and writes rows to
`generations`. Those two steps are what the decisions are made from — a
preview that skipped them would report "nothing to do" for every item whose
options the real round would have generated and then acted on, which is the
one way a safety preview must not be wrong. For the same reason it judges
every item against the state the refresh just fetched, not against what the
unwritten `items.json` still says. `--no-refresh` / `--no-think` skip the two
steps when that cost isn't wanted.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Sequence

from .. import policy as policy_mod
from .. import refresh as refresh_mod
from ..notify import base as notify_base
from ..store import Store
from . import execute as execute_mod
from . import generate as generate_mod
from . import options as options_mod
from .pool import PoolManager

_PRI_ORDER = {"P0": 0, "P1": 1, "P2": 2}

NO_OPTIONS_REASON = "还没有针对当前情况的决策选项（先跑 dbox think）"
ALREADY_PENDING_REASON = "已经在等你确认了"

# What `dbox/agents/execute.py` can actually carry out here: its own store
# actions, plus the one handler `dbox/notify/base.py:handlers_for()` provides.
# An option containing anything else (`shell`, `run`, `delete`) is reported as
# needing a person rather than marked pending — see `_blocking_reason()`.
EXECUTABLE_ACTION_TYPES = execute_mod.STORE_ACTION_TYPES | {"reply"}


def candidates(items: Sequence[dict[str, Any]], *, limit: int | None = None) -> list[dict[str, Any]]:
    """The items this round should act on, most urgent first — the same set
    `dbox think --all` generates options for (`generate.is_mine_to_move()`),
    in the same priority/due order."""
    hits = [raw for raw in items if isinstance(raw, dict) and generate_mod.is_mine_to_move(raw)]
    hits.sort(key=lambda raw: (_PRI_ORDER.get(raw.get("priority"), 9),
                               str(raw.get("due") or "9999-99-99"), str(raw.get("id") or "")))
    return hits[:limit] if limit is not None else hits


def _entry(raw_item: dict[str, Any], option: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    """One reported item. `plan` is what the option's actions would do, in the
    same wording `execute.py` writes into the history afterwards — so a
    `--dry-run` line and the real line read the same."""
    return {
        "item_id": str(raw_item.get("id") or ""),
        "title": str(raw_item.get("title") or ""),
        "option": str((option or {}).get("title") or (option or {}).get("label") or ""),
        "plan": options_mod.describe_actions((option or {}).get("actions")),
        **extra,
    }


def _blocking_reason(
    raw_item: dict[str, Any], option: dict[str, Any], *, channels: Sequence[notify_base.Channel]
) -> str | None:
    """Why this option couldn't run even if policy allowed it, or `None`.

    Checked before deciding, so an option that can't be carried out is
    reported as "needs you" instead of being marked pending: confirming it
    would only fail later. Two cases — an action type nothing here executes
    (`shell`/`run`/`delete`: this box proposes those, it doesn't run them),
    and a `reply` with no reachable conversation or no channel to use.
    """
    actions = [a for a in (option.get("actions") or []) if isinstance(a, dict)]
    if not actions:
        return execute_mod.NO_ACTIONS_REASON
    for action in actions:
        atype = str(action.get("type") or "")
        if atype not in EXECUTABLE_ACTION_TYPES:
            return f"没有能执行「{atype or '未知'}」动作的处理器，这一项要你自己来"
    if any(a.get("type") == "reply" for a in actions):
        ok, why = notify_base.can_reply(raw_item, channels=channels)
        if not ok:
            return why
    return None


def run_once(
    store: Store,
    conn: sqlite3.Connection,
    config: dict[str, Any] | None = None,
    *,
    data_dir: Path | str | None = None,
    limit: int | None = None,
    do_refresh: bool = True,
    do_think: bool = True,
    channels: Sequence[notify_base.Channel] = (),
    notifier: notify_base.Notifier | None = None,
    dry_run: bool = False,
    pool_manager: PoolManager | None = None,
) -> dict[str, Any]:
    """Runs (or, with `dry_run`, plans) one autopilot round.

    Returns `{"changed", "generated", "auto", "ask", "undecided", "errors",
    "dry_run"}` — `changed` is the ids whose watches moved during the
    refresh, `generated` how many items got fresh options, the rest are the
    four buckets described in this module's docstring.
    """
    config = config or {}
    data_dir = data_dir if data_dir is not None else store.data_dir
    policy_name = str(config.get("policy") or "balanced")
    result: dict[str, Any] = {
        "changed": [], "generated": 0, "auto": [], "ask": [], "undecided": [], "errors": [],
        "dry_run": dry_run,
    }

    items: list[dict[str, Any]]
    if do_refresh:
        refreshed = refresh_mod.refresh(store, config, dry_run=dry_run)
        result["changed"] = list(refreshed.changed_ids)
        # The refreshed items, not a re-read of the store. Under `dry_run` the
        # refresh deliberately saves nothing, so `items.json` still holds the
        # *pre*-refresh state: planning from it would miss every item the
        # refresh just woke (`ball_in_my_court` flipping waiting/snoozed →
        # todo) and judge the rest against stale `watch_state`, i.e. the
        # preview would report "nothing to do" for exactly the items the real
        # round goes on to handle. Without `dry_run` these are the same items
        # that were just written, so one code path serves both.
        items = list(refreshed.items)
    else:
        items = store.load(force=True).get("items", [])
    todo = candidates(items, limit=limit)

    if do_think:
        generated = generate_mod.generate_all(
            conn, todo, data_dir=data_dir, config=config, limit=limit, pool_manager=pool_manager,
        )
        result["generated"] = sum(1 for g in generated if g.get("status") == "ok")

    for raw in todo:
        item_id = str(raw.get("id") or "")
        if raw.get("pending_confirm"):
            result["ask"].append(_entry(raw, raw["pending_confirm"], reason=ALREADY_PENDING_REASON, pushed=False))
            continue

        # Deliberately `cache_get` on the item's *current* basis rather than
        # `latest_options()`: acting unattended on options generated for a
        # situation that has since moved on is exactly the mistake this box
        # exists to avoid. (A card a person is looking at can show the older
        # set — `dbox/lark/commands.py:options_for()` does — because they can
        # see for themselves whether it still applies.)
        cached = generate_mod.cache_get(conn, item_id, generate_mod.basis_hash(generate_mod.basis(raw)))
        if cached is None:
            result["undecided"].append(_entry(raw, None, reason=NO_OPTIONS_REASON))
            continue
        options = cached["options"]

        # `options.normalize()` guarantees index 0 is the recommended one.
        option = options[0]
        blocked = _blocking_reason(raw, option, channels=channels)
        if blocked is not None:
            result["undecided"].append(_entry(raw, option, reason=blocked))
            continue

        whitelisted = policy_mod.option_contact_whitelisted(option, raw_item=raw, config=config)
        if dry_run:
            decision = execute_mod.decide_option(
                option, policy=policy_name, contact_whitelisted=whitelisted,
                item_id=item_id, config=config,
            )
            bucket = "auto" if decision["decision"] == "auto" else "ask"
            result[bucket].append(_entry(raw, option, reason=decision["reason"], planned=True,
                                         **({"pushed": False} if bucket == "ask" else {"results": []})))
            continue

        try:
            outcome = execute_mod.execute_option(
                store, item_id, option,
                handlers=notify_base.handlers_for(raw, channels=channels),
                policy=policy_name, contact_whitelisted=whitelisted, config=config,
                actor=execute_mod.ACTOR_AGENT,
            )
        except ValueError as exc:  # includes notify_base.SendError
            result["errors"].append(_entry(raw, option, error=str(exc)))
            continue

        if outcome["decision"] == "auto":
            result["auto"].append(_entry(raw, option, reason=outcome["reason"], results=outcome["results"]))
            continue

        pushed = False
        if notifier is not None and outcome["reason"] != execute_mod.NO_ACTIONS_REASON:
            try:
                notifier.push_confirm(raw, option, outcome["reason"])
                pushed = True
            except (ValueError, RuntimeError) as exc:
                result["errors"].append(_entry(raw, option, error=f"推确认卡失败：{exc}"))
        result["ask"].append(_entry(raw, option, reason=outcome["reason"], pushed=pushed))

    return result


def needs_you(result: dict[str, Any]) -> int:
    """How many items this round left for the user: everything that wasn't
    handled automatically, whether it's waiting on a confirmation or has no
    runnable proposal at all."""
    return len(result["ask"]) + len(result["undecided"])

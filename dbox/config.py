"""TOML-backed config with defaults and `DBOX_*` environment overrides."""
from __future__ import annotations

import json
import os
import tomllib
from datetime import datetime, tzinfo as _tzinfo
from pathlib import Path
from typing import Any

from . import paths

ENV_PREFIX = "DBOX_"

DEFAULTS: dict[str, Any] = {
    "lang": "zh",
    "policy": "balanced",
    "data_dir": None,
    # Watcher command/credential sources (dbox/watchers/*.py) — never hardcoded,
    # so a different account, or a fake command in tests, can be swapped in.
    "lark": {
        "cli": "lark-cli", "user_id": "",
        # Lark bot credentials for dbox/lark/client.py. `app_secret_cmd` is a
        # shell command whose stdout is the app secret (e.g. `secret LARK_APP_SECRET`)
        # — never stored in this file in plaintext, same reasoning as jira.token_cmd below.
        "app_id": "", "app_secret_cmd": "", "api_base": "https://open.larksuite.com/open-apis",
        # Do-not-disturb window for `dbox lark push` (local time, "HH:MM").
        # Both empty = no window, i.e. a push goes out whenever it's asked to;
        # `quiet_from` later than `quiet_to` means the window crosses midnight.
        "quiet_from": "", "quiet_to": "",
        # Chats that are never a source of new items (e.g. your own private chat
        # with the DBox bot, where you give it commands). List of chat ids.
        "exclude_chats": [],
        # A Lark calendar whose events mark public holidays, e.g. "Public Holidays";
        # events whose summary starts with "(<holiday_tag>)" count as days off, on
        # which pushes ignore the quiet window. Empty = no holiday lookup.
        "holiday_calendar": "", "holiday_tag": "",
    },
    # Who "me" is. The engine recognises my own messages, @mentions of me and
    # people addressing me by name from these; `lark listen` obeys only
    # `lark_open_id`. Nothing about the user is hardcoded anywhere else.
    #   name             how prompts refer to you (e.g. "Ada Wu")
    #   aliases          how colleagues address you in text ("Ada", "Ada Wu"); used
    #                    to spot "Ada, can you…" and messages that name you
    #   email            your work email (its local part also counts as your name)
    #   role             one line for the prompts, e.g. "engineering lead"
    #   lark_open_id     your open_id under the DBox bot app (cards are pushed here)
    #   lark_cli_open_id your open_id as `lark-cli` (user identity) reports it;
    #                    open_ids differ per app, so this is usually a different id
    #   github           your GitHub login (whose reviews count as "mine")
    "me": {"name": "", "aliases": [], "email": "", "role": "",
           "lark_open_id": "", "lark_cli_open_id": "", "github": ""},
    # Discovery of new items (`dbox refresh`): mail senders (regexes) never worth
    # triaging, on top of the built-in no-reply / notification patterns.
    "discover": {"mail_ignore": []},
    # The time zone everything is stamped and windowed in: item/run timestamps,
    # "now" in prompts, the night window of cron/autocron, which failed runs are
    # recent enough to resume, when a dead run is reaped, Lark query start times.
    # An IANA name such as "Asia/Singapore"; empty = this machine's local zone.
    "time": {"tz": ""},
    # Sending as me. `web_plugin` is a command that sends through another channel
    # when the Lark API can't (external chats, attachments): JSON on stdin
    # {chat, text, files, thread_probe, mentions}, last stdout line {"ok", "info"}.
    # Empty = no such channel; those replies fail with a reason instead.
    # `review`: anything an agent run would post (chat messages, issue/PR
    # comments, ticket edits) is held until I approve it, then sent exactly as
    # written; full auto-handling never sends a reply on its own either.
    # `no_new_topics`: chat ids where nobody may start a new topic.
    # `apply_helpers`: file names of local ticket helpers that post only when run
    # as `<helper> --apply comment|transition|sync-cb|clone|attach <ticket> …`
    # (without --apply they only print); such a call is held like any other post.
    "send": {"web_plugin": "", "review": True, "no_new_topics": [], "apply_helpers": []},
    # Who the agent may answer without asking first (dbox/policy.py:
    # contact_whitelisted). Entries are matched against a reply action's `to`
    # or, when it has none, against every name in the item's `who` field.
    # Empty = nobody, so a fresh install never auto-sends under `balanced`.
    "contacts": {"whitelist": []},
    # `discover_jql` finds tickets newly assigned to me for `dbox refresh` to triage.
    "jira": {"base_url": "", "user_cmd": "secret JIRA_USER", "token_cmd": "secret JIRA_API_TOKEN",
             "discover_jql": ("assignee = currentUser() AND reporter != currentUser() AND statusCategory != Done "
                              "AND (created >= -26h OR assignee CHANGED TO currentUser() AFTER -26h)")},
    # `default_org` is prefixed to a bare repo name in `dbox add --pr repo#12`.
    "github": {"cli": "gh", "user": "", "default_org": ""},
    # `cli` is the executable `dbox run` invokes (see dbox/cli.py:cmd_run) —
    # config-driven like lark.cli/github.cli so a fake command can stand in
    # during tests instead of the real `claude` binary.
    # `permission_mode` is what `dbox run` passes as `--permission-mode`:
    # "bypassPermissions" (default — no permission prompts), or e.g.
    # "acceptEdits" / "default". Option generation runs with no tools at all.
    # `private_dirs`: running Claude sessions whose working directory is under one
    # of these are never read by discovery.
    "claude": {"home": "~/.claude", "cli": "claude", "permission_mode": "bypassPermissions",
               "private_dirs": []},
    # Execution engine (dbox/engine/). The TUI hands every write — executing an
    # option, close/done/waiting/snooze/restore, generating options, turning typed
    # text into actions, triggering a refresh — to the engine: one verb as the
    # last argv, a JSON payload on stdin, a JSON reply on stdout. `cmd` empty =
    # the built-in engine (`python -m dbox engine <verb>`); set it only to plug
    # in a different backend. `path`: extra directories put in front of PATH for
    # the commands the engine runs (lark-cli, gh, claude…).
    "engine": {"cmd": "", "timeout": 600, "path": []},
    # The agent (dbox/engine/agent.py): `pool` / `timeout` for option generation.
    # `model` / `light_model`: the model for work someone is waiting on (options,
    # interpreting what you typed, runs you start) and for unattended work
    # (triage, background pre-generation, autopilot); empty = the first / second
    # entry of the pool's `models.<pool>.order`, or the CLI's own default.
    # `fallback_*`: when Claude is unavailable, rerun through an
    # Anthropic-compatible endpoint (`fallback_base_url`, `fallback_model`, a
    # command printing its key in `fallback_key_cmd`); empty = no fallback.
    # `extra_rules_file`: a local file whose text is appended to every prompt —
    # your own house rules, kept out of this repository.
    # `name_aliases`: ["cy=chen yu", …] short names expanded when matching
    # related items. `run_cwd`: working directory of runs (default <data>/work).
    # `hosted`: whether the scheduled round (`dbox autocron`) lets the bot act on
    # items by itself — "off" (default: refresh, options and pushes only),
    # "safe" (tidy up: notes, next step, status, read-only checks; never sends)
    # or "full" (also picks the option you would pick and runs it). Empty (the
    # default) means off too, but an existing data directory is reminded that the
    # default changed. Turning it on or off in the app (b / B) or over Lark
    # overrides this until toggled back.
    "agent": {"pool": "claude", "timeout": 180, "model": "", "light_model": "",
              "fallback_base_url": "", "fallback_model": "", "fallback_key_cmd": "",
              "extra_rules_file": "", "name_aliases": [], "run_cwd": "", "hosted": ""},
    # Model pools for dbox/agents/pool.py. Each pool degrades in list order and
    # never substitutes for the other pool unless cross_pool_fallback=true.
    "models": {
        "claude": {"order": []},
        "gpt": {"order": []},
        "cross_pool_fallback": False,
    },
    # TUI dashboard header (dbox/tui/app.py:collect_stats).
    # `identity` replaces the auto-detected `user · host` in the header's bottom
    # right — set it to anything (or "-" to blank the slot) when recording
    # screencasts, so a demo never shows a real account or machine name.
    # `refresh_interval` is how often `dbox refresh` is expected to run, in
    # seconds; the header's `↻ Ns` countdown is measured against it.
    # `theme`: "mono" (black / white / grey only, the default) or "color"
    # (bright ANSI accents). `DBOX_THEME` overrides it.
    "ui": {"identity": "", "refresh_interval": 300, "theme": "mono"},
    # Screenshot renderer (tools/shot.py). `font` pins the TrueType face used to
    # rasterize the character grid, as a path with an optional `#index` for a
    # TTC collection (e.g. "~/Library/Fonts/Sarasa-SuperTTC.ttc#217"); empty
    # means "probe the built-in candidate list". `DBOX_SHOT_FONT` overrides it.
    "shot": {"font": ""},
    # Per-item overrides, e.g. `[items.D12]\npolicy = "conservative"`. Item ids
    # are free-form (not known at schema-definition time), so this table's
    # keys are exempt from the unknown-key check; only the per-item fields
    # (currently just `policy`) are validated.
    "items": {},
}

_ITEM_OVERRIDE_SCHEMA: dict[str, Any] = {"policy": "balanced"}


HOSTED_LEVELS = ("off", "safe", "full")


class ConfigError(ValueError):
    pass


def _load_toml(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open("rb") as f:
        try:
            return tomllib.load(f)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"invalid TOML in {path}: {exc}") from exc


def _validate(data: dict, defaults: dict = DEFAULTS, prefix: str = "") -> None:
    for key, value in data.items():
        if prefix == "" and key == "items":
            if not isinstance(value, dict):
                raise ConfigError("items must be a table")
            for item_id, item_cfg in value.items():
                if not isinstance(item_cfg, dict):
                    raise ConfigError(f"items.{item_id} must be a table")
                _validate(item_cfg, _ITEM_OVERRIDE_SCHEMA, prefix=f"items.{item_id}.")
            continue
        if key not in defaults:
            raise ConfigError(f"unknown config key: {prefix}{key}")
        if isinstance(defaults[key], dict):
            if not isinstance(value, dict):
                raise ConfigError(f"{prefix}{key} must be a table")
            _validate(value, defaults[key], prefix=f"{prefix}{key}.")
        elif f"{prefix}{key}" == "agent.hosted" and value not in ("", *HOSTED_LEVELS):
            raise ConfigError(f"agent.hosted must be one of {', '.join(HOSTED_LEVELS)}, not {value!r}")
        elif f"{prefix}{key}" == "time.tz" and value:
            try:
                _zone(str(value))
            except (ValueError, OSError) as exc:
                raise ConfigError(f"time.tz: unknown time zone {value!r}") from exc


def _zone(name: str) -> _tzinfo:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(name) from exc


def _local_zone_name(env=None, localtime: str = "/etc/localtime") -> str:
    """This machine's IANA zone name: `TZ` (":Area/City" too), else the zone the
    /etc/localtime link points into; "" when neither names one."""
    env = os.environ if env is None else env
    for name in (str(env.get("TZ") or "").lstrip(":"), _link_zone_name(localtime)):
        if name:
            try:
                _zone(name)
            except (ValueError, OSError):
                continue
            return name
    return ""


def _link_zone_name(localtime: str) -> str:
    try:
        target = os.path.realpath(localtime) if os.path.islink(localtime) else ""
    except OSError:
        return ""
    i = target.find("zoneinfo/")
    return target[i + len("zoneinfo/"):] if i >= 0 else ""


def local_zone(env=None, localtime: str = "/etc/localtime") -> _tzinfo:
    """This machine's zone with its DST rules (a ZoneInfo); a fixed offset only
    when no zone name can be found. Read on every call, so a long-running
    process follows a change of the machine's zone."""
    name = _local_zone_name(env, localtime)
    return _zone(name) if name else datetime.now().astimezone().tzinfo


def tzinfo(cfg: dict | None) -> _tzinfo:
    """The configured `[time] tz`, or this machine's local zone when it is empty
    (resolved now, not cached: call it when you need the zone)."""
    name = str(((cfg or {}).get("time") or {}).get("tz") or "").strip()
    if name:
        return _zone(name)
    return local_zone()


TZ_MARKER = "meta.json"
TZ_UNMARKED_WARNING = "旧数据的时间没有时区标记，请在 [time] tz 写明它们用的时区"
_DATA_FILES = ("items.json", "agent.db")


def check_tz_marker(data_dir, cfg: dict | None) -> str | None:
    """Keeps `<data>/meta.json`'s `tz` — the zone the stamps in this directory are written in.

    A new (or still empty) data directory is marked with `[time] tz`, or the
    machine's zone when that is empty. Existing data without a marker is marked
    only when `[time] tz` says which zone it is in; otherwise nothing is guessed
    and the returned warning is for the caller to print (None = all good)."""
    box = Path(data_dir).expanduser()
    marker = box / TZ_MARKER
    try:
        meta = json.loads(marker.read_text(encoding="utf-8")) if marker.exists() else {}
    except (OSError, ValueError):
        meta = {}
    if isinstance(meta, dict) and meta.get("tz"):
        return None
    configured = str(((cfg or {}).get("time") or {}).get("tz") or "").strip()
    has_data = any((box / f).exists() for f in _DATA_FILES)
    if has_data and not configured:
        return TZ_UNMARKED_WARNING
    name = configured or _local_zone_name() or datetime.now().astimezone().strftime("%z")
    try:
        box.mkdir(parents=True, exist_ok=True)
        meta = meta if isinstance(meta, dict) else {}
        marker.write_text(json.dumps({**meta, "tz": name}, ensure_ascii=False) + "\n", encoding="utf-8")
    except OSError:
        pass
    return None


def _merge(defaults: dict, override: dict) -> dict:
    merged = dict(defaults)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _env_overrides() -> dict:
    """Only scalar top-level keys (lang/policy/data_dir) are env-overridable;
    nested tables (lark/jira/...) are configured via the TOML file only."""
    overrides: dict[str, Any] = {}
    for key, default in DEFAULTS.items():
        if isinstance(default, dict):
            continue
        env_name = ENV_PREFIX + key.upper()
        if env_name in os.environ:
            overrides[key] = os.environ[env_name]
    return overrides


def load(path: Path | None = None) -> dict:
    path = path or paths.config_file()
    file_data = _load_toml(path)
    _validate(file_data)
    merged = _merge(DEFAULTS, file_data)
    merged.update(_env_overrides())
    return merged

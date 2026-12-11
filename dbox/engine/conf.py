"""Local settings the engine reads at call time: data directory, who "me" is,
Lark / Jira / model / path settings — all from `config.toml`, nothing hardcoded.

Every engine module reads `S` (a `Settings`) when it needs a value, never at
import time, so `configure()` (CLI start-up, tests) takes effect everywhere.

Storage compatibility: a message or history entry that is "mine" is stored
with the key `kan` (`ME_KEY`) — the key existing decision-box data already
uses. Readers accept `kan`, `me` and `mine` (`is_me`): the built-in watchers
flag my own messages `mine`, older stored data uses `me`.
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any

ME_KEY = 'kan'          # storage key meaning "this was me" (kept for existing data)
ME_BY = 'kan'           # history `by` value for things I did myself (same reason)
# history `by` values that mean "I did this myself" — one list, shared with dbox/bucket.py
from ..bucket import ME_ACTORS  # noqa: E402


def is_me(m: Any) -> bool:
    """A message / brief written by me: the one test every "is this mine" check goes through."""
    return isinstance(m, dict) and bool(m.get('kan') or m.get('me') or m.get('mine'))


def msg_time(value: Any) -> str:
    """Comparable message time: "2026-12-09T14:31:00" and "2026-12-09 14:31" both read with a space."""
    return str(value or '').replace('T', ' ')


def _alias_re(alias: str) -> str:
    return r'\s*'.join(re.escape(p) for p in alias.split())


class Settings:
    """Snapshot of the config the engine needs, plus paths under the data dir."""

    def __init__(self, cfg: dict | None = None, data_dir: str | os.PathLike | None = None):
        from .. import config as config_mod
        from .. import paths as paths_mod
        self.cfg = cfg if cfg is not None else config_mod.DEFAULTS
        box = Path(data_dir).expanduser() if data_dir else paths_mod.resolve_data_dir(None, self.cfg)
        self.box = str(box)
        me = self.cfg.get('me') or {}
        lark = self.cfg.get('lark') or {}
        agent = self.cfg.get('agent') or {}
        self.hosted = str(agent.get('hosted') or '')   # [agent] hosted：off / safe / full；空 = 没写（按 off）
        self.me_name = str(me.get('name') or '我')
        self.me_role = str(me.get('role') or '')
        self.me_email = str(me.get('email') or '')
        # how people address me in text, longest first ("Ada Wu" before "Ada")
        self.me_aliases = sorted({str(a) for a in (me.get('aliases') or []) if str(a).strip()}, key=len, reverse=True)
        # open_id under the dbox bot app (cards go here; `lark listen` obeys only this sender)
        self.me_lark_open_id = str(me.get('lark_open_id') or lark.get('user_id') or '')
        # open_id as lark-cli (user identity) reports it: recognises my own messages and @me
        self.me_cli_id = str(me.get('lark_cli_open_id') or '')
        self.github_user = str(me.get('github') or (self.cfg.get('github') or {}).get('user') or '')
        self.github_org = str((self.cfg.get('github') or {}).get('default_org') or '')
        self.lark_cli = str(lark.get('cli') or 'lark-cli')
        self.gh_cli = str((self.cfg.get('github') or {}).get('cli') or 'gh')
        self.claude_cli = str((self.cfg.get('claude') or {}).get('cli') or 'claude')
        self.claude_home = os.path.expanduser(str((self.cfg.get('claude') or {}).get('home') or '~/.claude'))
        self.private_dirs = [os.path.expanduser(str(d)) for d in (self.cfg.get('claude') or {}).get('private_dirs') or []]
        self.exclude_chats = set(lark.get('exclude_chats') or [])
        self.app_id = str(lark.get('app_id') or '')
        self.app_secret_cmd = str(lark.get('app_secret_cmd') or '')
        self.api_base = str(lark.get('api_base') or 'https://open.larksuite.com/open-apis').rstrip('/')
        self.quiet_from = str(lark.get('quiet_from') or '')
        self.quiet_to = str(lark.get('quiet_to') or '')
        self.holiday_calendar = str(lark.get('holiday_calendar') or '')
        self.holiday_tag = str(lark.get('holiday_tag') or '').upper()
        jira = self.cfg.get('jira') or {}
        self.jira_base = str(jira.get('base_url') or '').rstrip('/')
        self.jira_user_cmd = str(jira.get('user_cmd') or '')
        self.jira_token_cmd = str(jira.get('token_cmd') or '')
        self.jira_discover_jql = str(jira.get('discover_jql') or '')
        disc = self.cfg.get('discover') or {}
        ignore = [str(x) for x in disc.get('mail_ignore') or []]
        self.mail_ignore_re = re.compile('|'.join(ignore), re.I) if ignore else None
        self.model = str(agent.get('model') or '')
        self.light_model = str(agent.get('light_model') or '') or self.model
        if not self.model:
            pool = str(agent.get('pool') or 'claude')
            order = [str(x) for x in (((self.cfg.get('models') or {}).get(pool) or {}).get('order') or [])
                     if str(x) and str(x) != 'default']
            self.model = order[0] if order else ''
            self.light_model = str(agent.get('light_model') or '') or (order[1] if len(order) > 1 else self.model)
        self.fallback_base_url = str(agent.get('fallback_base_url') or '')
        self.fallback_model = str(agent.get('fallback_model') or '')
        self.fallback_key_cmd = str(agent.get('fallback_key_cmd') or '')
        self.permission_mode = str((self.cfg.get('claude') or {}).get('permission_mode') or 'bypassPermissions')
        self.extra_rules_file = os.path.expanduser(str(agent.get('extra_rules_file') or ''))
        self.name_aliases = {}
        for pair in agent.get('name_aliases') or []:
            k, _, v = str(pair).partition('=')
            if k.strip() and v.strip():
                self.name_aliases[k.strip().lower()] = v.strip().lower()
        self.run_cwd = os.path.expanduser(str(agent.get('run_cwd') or '')) or os.path.join(self.box, 'work')
        snd = self.cfg.get('send') or {}
        self.web_plugin = str(snd.get('web_plugin') or '')
        self.send_review = snd.get('review', True) is not False
        self.no_new_topics = [str(x) for x in snd.get('no_new_topics') or [] if str(x).strip()]
        self.apply_helpers = {os.path.basename(str(x).strip()) for x in snd.get('apply_helpers') or [] if str(x).strip()}
        self.path_extra = [os.path.expanduser(str(p)) for p in (self.cfg.get('engine') or {}).get('path') or []]
        self.no_agent = False          # set by --dry-run: never start a model call
        self.no_save = False           # set by --dry-run: never write items.json
        self._build_res()

    # ---- paths under the data dir ----
    @property
    def data(self) -> str:
        return os.path.join(self.box, 'items.json')

    @property
    def lock(self) -> str:
        return os.path.join(self.box, '.lock')

    @property
    def agent_db(self) -> str:
        return os.path.join(self.box, 'agent.db')

    @property
    def run_dir(self) -> str:
        return os.path.join(self.box, 'runs')

    @property
    def bot_pause_file(self) -> str:
        return os.path.join(self.box, 'bot_paused')

    @property
    def hosted_level_file(self) -> str:
        return os.path.join(self.box, 'hosted_level')

    @property
    def hosted_since_file(self) -> str:
        return os.path.join(self.box, 'hosted_since')

    @property
    def claude_down_file(self) -> str:
        return os.path.join(self.box, 'claude_down.json')

    @property
    def holiday_file(self) -> str:
        return os.path.join(self.box, 'holidays.json')

    # ---- who "me" is in text ----
    def _build_res(self) -> None:
        cid = re.escape(self.me_cli_id) if self.me_cli_id else r'(?!x)x'
        self.me_at_re = re.compile(r'<at\b[^>]*\buser_id="' + cid + '"')
        alts = []
        for a in self.me_aliases:
            alt = _alias_re(a)
            # "Ada" must not swallow the start of "Ada Wu" (the longer alias is tried first)
            for longer in self.me_aliases:
                if longer != a and longer.lower().startswith(a.lower() + ' '):
                    alt += r'(?!\s*' + _alias_re(longer[len(a):].strip()) + r'(?![A-Za-z]))'
            alts.append(alt)
        if alts:
            self.me_address_re = re.compile(
                r'^\s*(?:(?:hi|hello|hey|dear)\s*,?\s*)?@?\s*(?:' + '|'.join(alts) + r')(?![A-Za-z])'
                r"(?!\s*(?:的|说|是|那边|这边|他|也|已|is\b|was\b|has\b|will\b|and\b|['’]s\b))"
                r'\s*(?:[,，:：、!！~～]|哥|\s|$)', re.I)
        else:
            self.me_address_re = re.compile(r'(?!x)x')
        names = [r'(?<![A-Za-z])' + _alias_re(a) + r'(?![A-Za-z])' for a in self.me_aliases]
        if self.me_email:
            # the email's local part as a whole token: "ada.wu" yes, "nevada.wuhan" / "xada.wu2" no
            names.append(r'(?<![A-Za-z0-9_.-])' + re.escape(self.me_email.split('@')[0]) + r'(?![A-Za-z0-9_-])')
        self.name_re = re.compile('|'.join(names), re.I) if names else re.compile(r'(?!x)x')
        self.search_query = min(self.me_aliases, key=len) if self.me_aliases else ''

    # ---- subprocesses ----
    @property
    def pkg_root(self) -> str:
        """Directory holding the `dbox` package, so `python -m dbox` works from any cwd."""
        return str(Path(__file__).resolve().parents[2])

    def env(self, **extra: str) -> dict:
        base = [p for p in os.environ.get('PATH', '').split(':') if p]
        path = list(dict.fromkeys(self.path_extra + base + ['/opt/homebrew/bin', '/usr/local/bin', '/usr/bin', '/bin']))
        pp = [self.pkg_root] + [p for p in os.environ.get('PYTHONPATH', '').split(':') if p and p != self.pkg_root]
        return dict(os.environ, LARKSUITE_CLI_NO_UPDATE_NOTIFIER='1', LARKSUITE_CLI_NO_SKILLS_NOTIFIER='1',
                    DBOX_DATA_DIR=self.box, PATH=':'.join(path), PYTHONPATH=':'.join(pp), **extra)

    def dbox_argv(self, *args: str) -> list[str]:
        """`python -m dbox --data <box> <args>` for child processes."""
        return [sys.executable, '-m', 'dbox', '--data', self.box, *args]

    def secret(self, cmd: str) -> str:
        """Runs a credential command (e.g. `secret JIRA_API_TOKEN`) and returns its stdout."""
        if not cmd:
            return ''
        try:
            r = subprocess.run(shlex.split(cmd), capture_output=True, text=True, env=self.env(), timeout=30)
        except (OSError, subprocess.SubprocessError):
            return ''
        return r.stdout.strip() if r.returncode == 0 else ''

    @property
    def attach_dir(self) -> str:
        """Files a run wants sent along with a reply live in <attach_dir>/<item id>/ (build_context lists them)."""
        return os.path.join(self.box, 'attachments')

    @property
    def tz(self) -> tzinfo:
        """[time] tz；空 = 本机时区（带夏令时规则）。每次现取：常驻进程跟着本机时区变。"""
        from .. import config as config_mod
        return config_mod.tzinfo(self.cfg)

    @property
    def tz_label(self) -> str:
        """提示词里的时区：整点写「UTC+8」，非整点写「UTC+5:30」。"""
        off = datetime.now(self.tz).utcoffset()
        minutes = int(off.total_seconds() // 60) if off is not None else 0
        sign, minutes = ('-' if minutes < 0 else '+'), abs(minutes)
        h, m = divmod(minutes, 60)
        return f"UTC{sign}{h}" + (f":{m:02d}" if m else '')

    def P(self, text: str) -> str:
        """Prompt / note template: `{ME}` → my name, `{ME_ROLE}` → "（role）" or "",
        `{ATTACH}` → the attachments directory, `{TZ}` → the time zone ("UTC+8", "UTC+5:30")."""
        role = f'（{self.me_role}）' if self.me_role else ''
        return (text.replace('{ME_ROLE}', role).replace('{ME}', self.me_name).replace('{ATTACH}', self.attach_dir)
                .replace('{TZ}', self.tz_label))

    def extra_rules(self) -> str:
        if not self.extra_rules_file:
            return ''
        try:
            text = Path(self.extra_rules_file).read_text(encoding='utf-8').strip()
        except OSError:
            return ''
        return ('\n\n本机补充规则（优先于上面的通用规则）：\n' + text) if text else ''

    @property
    def tmp(self) -> str:
        return tempfile.gettempdir()


S = Settings()
_configured = False


def configure(cfg: dict | None = None, data_dir: str | os.PathLike | None = None) -> Settings:
    """(Re)build the settings. `cfg=None` loads config.toml; `data_dir=None`
    resolves it the usual way (`--data` > `DBOX_DATA_DIR` > config > XDG)."""
    global _configured
    if cfg is None:
        from .. import config as config_mod
        cfg = config_mod.load()
    # rebuilt in place: modules hold `from .conf import S`, so the object must stay the same one
    S.__init__(cfg, data_dir)
    _configured = True
    return S


def ensure() -> Settings:
    if not _configured:
        configure()
    return S


def tz() -> tzinfo:
    """The engine's time zone ([time] tz, else this machine's), read at call time."""
    return ensure().tz


def stamp(epoch: float | None = None, fmt: str = '%Y-%m-%d %H:%M') -> str:
    """An epoch (default: now) written in the engine's time zone."""
    return datetime.fromtimestamp(time.time() if epoch is None else epoch, tz()).strftime(fmt)


def iso(stamp: str) -> str:
    """"2026-12-09 14:31" (engine stamp, in [time] tz) → "2026-12-09T14:31:00+08:00" for Lark queries."""
    return datetime.strptime(str(stamp).replace('T', ' ')[:16], '%Y-%m-%d %H:%M').replace(tzinfo=tz()).isoformat(timespec='seconds')

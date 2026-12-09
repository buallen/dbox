"""Minimal Lark OpenAPI client: tenant-token caching, sending/replying to/
patching interactive cards, and a thin wrapper around the long-lived event
subscription used by `dbox lark serve`.

Ported from the `token()` / `send_card()` / `_reply()` / `patch_card()`
functions in the legacy `dbox_lark.py`, generalized so the app id/secret
come from `config["lark"]` (never hardcoded, never stored in plaintext —
`app_secret_cmd` is a shell command whose stdout is the secret, same
convention as `jira.token_cmd` in `dbox/watchers/jira.py`) and so the HTTP
transport is injectable: tests pass a fake `transport` and never touch the
network, `LarkClient()` with no argument uses the real one.
"""
from __future__ import annotations

import json
import subprocess
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from ..watchers import base

Transport = Callable[[str, str, dict[str, str], bytes | None], dict[str, Any]]


def http_transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> dict[str, Any]:
    """Real HTTP transport. Ported from legacy `_call()`'s request/response handling."""
    req = urllib.request.Request(url, body, headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        try:
            return json.load(exc)
        except ValueError:
            return {"code": exc.code, "msg": str(exc)}
    except (urllib.error.URLError, TimeoutError) as exc:
        return {"code": -1, "msg": str(exc)}


class LarkClient:
    """`config["lark"]` holds `app_id`, `app_secret_cmd`, `api_base`.
    `transport`/`now` are swappable for tests; real callers leave them default.
    """

    def __init__(
        self,
        config: dict[str, Any],
        *,
        transport: Transport | None = None,
        now: Callable[[], float] | None = None,
    ) -> None:
        self._lark_cfg = config.get("lark") or {}
        self._transport = transport or http_transport
        self._now = now or time.time
        self._token: str | None = None
        self._token_exp = 0.0

    def _api_base(self) -> str:
        return self._lark_cfg.get("api_base") or "https://open.larksuite.com/open-apis"

    def _secret(self) -> str:
        cmd = self._lark_cfg.get("app_secret_cmd") or ""
        if not cmd:
            return ""
        out, err = base.run_command(cmd.split())
        return (out or "").strip() if not err else ""

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None, *, auth: bool = True) -> dict[str, Any]:
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if auth:
            headers["Authorization"] = "Bearer " + self.token()
        payload = json.dumps(body).encode() if body is not None else None
        return self._transport(method, self._api_base() + path, headers, payload)

    def open_id_by_email(self, email: str) -> tuple[str | None, str | None]:
        """`(open_id, error)` of the person with this email, as seen by *this* app —
        open_ids differ per app, so a DBox bot has to look its owner up itself.
        Needs the `contact:user.id:readonly` scope."""
        data = self._call("POST", "/contact/v3/users/batch_get_id?user_id_type=open_id",
                          {"emails": [email]})
        if data.get("code") not in (0, None):
            return None, f"{data.get('code')}: {data.get('msg')}"
        users = ((data.get("data") or {}).get("user_list") or [])
        uid = users[0].get("user_id") if users else None
        return (uid, None) if uid else (None, "no user with that email (or the app can't see them)")

    def token(self) -> str:
        if self._token and self._now() < self._token_exp - 300:
            return self._token
        app_id = self._lark_cfg.get("app_id") or ""
        data = self._call(
            "POST", "/auth/v3/tenant_access_token/internal",
            {"app_id": app_id, "app_secret": self._secret()}, auth=False,
        )
        if data.get("code") != 0:
            raise RuntimeError(f"Lark 令牌获取失败：{data.get('code')} {data.get('msg')}")
        self._token = data["tenant_access_token"]
        self._token_exp = self._now() + int(data.get("expire", 3600))
        return self._token

    def send_card(self, receive_id: str, card: dict[str, Any]) -> tuple[str | None, str | None]:
        data = self._call(
            "POST", "/im/v1/messages?receive_id_type=open_id",
            {"receive_id": receive_id, "msg_type": "interactive", "content": json.dumps(card, ensure_ascii=False)},
        )
        if data.get("code") != 0:
            return None, f"{data.get('code')} {data.get('msg')}"
        return (data.get("data") or {}).get("message_id"), None

    def _reply(self, message_id: str, msg_type: str, content: dict[str, Any], thread: bool) -> dict[str, Any]:
        body: dict[str, Any] = {"msg_type": msg_type, "content": json.dumps(content, ensure_ascii=False)}
        if thread:
            body["reply_in_thread"] = True
        return self._call("POST", f"/im/v1/messages/{message_id}/reply", body)

    def reply_text(self, message_id: str, text: str, thread: bool = False) -> str | None:
        data = self._reply(message_id, "text", {"text": text}, thread)
        if data.get("code") != 0:
            return f"{data.get('code')} {data.get('msg')}"
        return None

    def reply_card(self, message_id: str, card: dict[str, Any], thread: bool = False) -> tuple[str | None, str | None]:
        data = self._reply(message_id, "interactive", card, thread)
        if data.get("code") == 0:
            return data["data"]["message_id"], None
        return self.send_card(self._lark_cfg.get("user_id") or "", card)

    def patch_card(self, message_id: str, card: dict[str, Any]) -> str | None:
        data = self._call("PATCH", f"/im/v1/messages/{message_id}", {"content": json.dumps(card, ensure_ascii=False)})
        if data.get("code") != 0:
            return f"{data.get('code')} {data.get('msg')}"
        return None


def cli_open_id(cli: str) -> tuple[str | None, str | None]:
    """`(open_id, error)` of me as lark-cli's user identity sees it (`lark-cli auth status`).
    That is a different app from the DBox bot, so the id differs from `open_id_by_email`;
    the engine needs this one to tell my own messages from the other side's."""
    try:
        proc = subprocess.run([cli, "auth", "status"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, str(exc)
    out = proc.stdout or ""
    try:
        data = json.loads(out[out.index("{"):])
    except ValueError:
        return None, (proc.stderr or out).strip()[-200:] or f"exit {proc.returncode}"
    user = ((data.get("identities") or {}).get("user") or {}) if isinstance(data, dict) else {}
    open_id = str(user.get("openId") or user.get("open_id") or "")
    if not open_id:
        return None, str(user.get("message") or "lark-cli has no logged-in user (run lark-cli auth login)")
    return open_id, None


def listen(config: dict[str, Any], on_event: Callable[[Any], None]) -> None:
    """Starts the long-lived WebSocket event subscription for `dbox lark serve`.

    `lark-oapi` is an optional dependency (install with `pip install dbox[lark]`)
    — everything else in this package works without it, so the import is
    deferred to here rather than at module load time.
    """
    try:
        import lark_oapi as lark
    except ImportError as exc:
        raise RuntimeError(
            "`dbox lark serve` 需要 lark-oapi：`pip install dbox[lark]`"
        ) from exc

    lark_cfg = config.get("lark") or {}
    app_id = lark_cfg.get("app_id") or ""
    secret_cmd = lark_cfg.get("app_secret_cmd") or ""
    secret_out, secret_err = base.run_command(secret_cmd.split()) if secret_cmd else (None, "lark.app_secret_cmd 未配置")
    if secret_err:
        raise RuntimeError(f"取不到 Lark app secret：{secret_err}")

    handler = lark.EventDispatcherHandler.builder("", "").register_p2_im_message_receive_v1(on_event).build()
    lark.ws.Client(app_id, (secret_out or "").strip(), event_handler=handler, domain=lark.LARK_DOMAIN).start()

"""Watcher registry. Importing this package registers all 7 built-in watch
types (see docs/design-v5.md) against the plugin registry in `base`."""
from __future__ import annotations

from . import base
from . import claude_session, github_pr, jira, lark_chat, lark_task, lark_thread, mail

WatchState = base.WatchState
WatcherPlugin = base.WatcherPlugin
default_label = base.default_label
get = base.get
register = base.register
registered_types = base.registered_types

# The submodules are imported purely for their registration side effect
# (each calls `base.register()` at import time); listing them in __all__
# tells pyflakes they're intentionally unused as names.
__all__ = [
    "WatchState", "WatcherPlugin", "default_label", "get", "register", "registered_types",
    "claude_session", "github_pr", "jira", "lark_chat", "lark_task", "lark_thread", "mail",
]

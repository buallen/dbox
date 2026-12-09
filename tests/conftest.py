"""Shared test isolation for the engine.

The CLI points the engine at its data directory by setting `DBOX_DATA_DIR`
and rebuilding `engine.conf.S`; in-process tests must not leak either into
the next test (config.load() folds `DBOX_DATA_DIR` into `data_dir`).
"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolated_engine_state(monkeypatch: pytest.MonkeyPatch):
    # setenv-then-delenv makes monkeypatch remove whatever a test sets later
    for name in ("DBOX_DATA_DIR", "DBOX_DRYRUN_SEND", "DBOX_NO_DISCOVER", "DBOX_ITEM", "DBOX_RUN_ID"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    yield
    from dbox.engine import conf

    conf._configured = False
    conf.S.no_agent = conf.S.no_save = False

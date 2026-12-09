"""Engine tests run against a throw-away data directory and a fictional "me".

Every test gets `conf.S` configured for Ada Wu (aliases Ada / Ada Wu / Wu Ada,
lark-cli open_id `ME_CLI`) with `tmp_path` as the data directory, so items.json,
agent.db and the send ledger never touch real data. `reconfigure(**top)` swaps
top-level config tables (e.g. `policy="aggressive"`) for one test.
"""
from __future__ import annotations

import copy

import pytest

from dbox import config as config_mod
from dbox.engine import agent, conf, core

ME_CLI = "ou_me_cli"
ME_BOT = "ou_me_bot"


def make_cfg(**top):
    cfg = copy.deepcopy(config_mod.DEFAULTS)
    cfg["me"].update(name="Ada Wu", aliases=["Ada", "Ada Wu", "Wu Ada"], email="ada.wu@example.com",
                     lark_cli_open_id=ME_CLI, lark_open_id=ME_BOT)
    cfg["lark"]["cli"] = "false"          # a real lark-cli is never reached from a test
    cfg["claude"]["cli"] = "false"
    cfg.update(top)
    return cfg


@pytest.fixture(autouse=True)
def engine(tmp_path, monkeypatch):
    for name in ("DBOX_DRYRUN_SEND", "DBOX_RUN_ID", "DBOX_ITEM", "DBOX_NO_DISCOVER"):
        monkeypatch.delenv(name, raising=False)
    core._CHAT_META.clear()
    agent._memo.clear()
    yield conf.configure(make_cfg(), tmp_path)
    core._CHAT_META.clear()
    agent._memo.clear()


@pytest.fixture
def reconfigure(tmp_path):
    def _do(**top):
        return conf.configure(make_cfg(**top), tmp_path)
    return _do

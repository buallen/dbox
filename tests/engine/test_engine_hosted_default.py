"""托管默认关：没在配置里写 [agent] hosted = "safe"/"full"、也没按 b/B（或 Lark 里「托管」）打开时，
autocron 只刷新、出选项、推卡，不跑 bot 自动处理，夜里也不跑。"""
from __future__ import annotations

import copy
import os
from datetime import datetime
from types import SimpleNamespace

import pytest

from dbox import config as config_mod
from dbox.engine import core


def _agent_cfg(hosted):
    a = copy.deepcopy(config_mod.DEFAULTS["agent"])
    a["hosted"] = hosted
    return a


@pytest.fixture
def autocron(engine, monkeypatch):
    """autocron 一轮里除托管以外的部分都换成空操作，只看 autopilot 有没有被调用。"""
    calls = []
    monkeypatch.setattr(core, "now", lambda: datetime(2026, 12, 2, 12, 0, tzinfo=core.tz()))
    monkeypatch.setattr(core, "resume_interrupted", lambda **k: None)
    monkeypatch.setattr(core, "refresh", lambda db, quiet=False, only=None: [])
    monkeypatch.setattr(core, "load_agent", lambda: SimpleNamespace(
        archive_stale_reports=lambda *a, **k: 0, pregenerate=lambda *a, **k: (0, 0, [])))
    monkeypatch.setattr(core, "load_lark", lambda: SimpleNamespace(push=lambda *a, **k: []))
    monkeypatch.setattr(core, "autopilot", lambda **k: calls.append("safe") or ([], 0))
    monkeypatch.setattr(core, "autopilot_full", lambda **k: calls.append("full") or ([], 0))
    core.save({"items": []})
    return calls


def test_hosting_is_off_by_default(engine):
    assert core.hosted_level() == ""


def test_autocron_does_not_run_the_bot_by_default(autocron, capsys):
    core.main(["autocron"])
    assert autocron == []
    assert "[agent] hosted" in capsys.readouterr().out


@pytest.mark.parametrize("level,expect", [("safe", ["safe"]), ("full", ["safe", "full"])])
def test_explicit_config_turns_the_bot_on(autocron, reconfigure, level, expect):
    reconfigure(agent=_agent_cfg(level))
    assert core.hosted_level() == level
    core.main(["autocron"])
    assert autocron == expect


def test_pause_file_still_pauses_a_configured_bot(autocron, reconfigure):
    reconfigure(agent=_agent_cfg("safe"))
    open(core.S.bot_pause_file, "w").write("paused\n")
    core.main(["autocron"])
    assert autocron == []


def test_turning_it_on_in_the_app_works_without_config(engine):
    os.makedirs(core.S.box, exist_ok=True)
    open(core.S.hosted_level_file, "w").write("full")
    assert core.hosted_level() == "full"


def test_night_round_is_skipped_when_not_hosted(autocron, monkeypatch):
    ran = []
    monkeypatch.setattr(core, "now", lambda: datetime(2026, 12, 2, 2, 0, tzinfo=core.tz()))
    monkeypatch.setattr(core, "refresh", lambda db, quiet=False, only=None: ran.append(1) or [])
    core.main(["autocron"])
    assert ran == [] and autocron == []


def test_unknown_hosted_value_is_a_config_error():
    with pytest.raises(config_mod.ConfigError):
        config_mod._validate({"agent": {"hosted": "always"}})


HOSTED_NOTICE = "托管默认已改为关闭；要保持原来的自动处理，在 [agent] hosted 写 safe"


def test_existing_data_dir_is_told_hosting_is_now_off(autocron, capsys):
    core.main(["autocron"])
    assert HOSTED_NOTICE in capsys.readouterr().err


@pytest.mark.parametrize("setup", ["explicit_off", "level_file", "pause_file", "new_dir"])
def test_no_notice_once_the_choice_is_explicit_or_the_dir_is_new(autocron, reconfigure, capsys, setup):
    if setup == "explicit_off":
        reconfigure(agent=_agent_cfg("off"))
    elif setup == "level_file":
        open(core.S.hosted_level_file, "w").write("safe")
    elif setup == "pause_file":
        open(core.S.bot_pause_file, "w").write("paused\n")
    else:
        os.remove(core.S.data)
    core.main(["autocron"])
    assert HOSTED_NOTICE not in capsys.readouterr().err

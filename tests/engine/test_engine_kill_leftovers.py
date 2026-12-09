"""续跑前收掉旧 agent：认的是配置里的 [claude] cli（绝对路径或文件名），不只是字面的 `claude`。"""
from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from dbox import config as config_mod
from dbox.engine import agent


@pytest.fixture
def ps(monkeypatch):
    killed = []
    lines = []
    monkeypatch.setattr(agent.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="\n".join(lines) + "\n"))
    monkeypatch.setattr(agent, "stop_tree", lambda pid, grace=10: killed.append(pid))
    return lines, killed


def _claude(cli):
    c = copy.deepcopy(config_mod.DEFAULTS["claude"])
    c["cli"] = cli
    return c


def test_absolute_path_cli_is_recognised(engine, reconfigure, ps):
    lines, killed = ps
    reconfigure(claude=_claude("/opt/tools/bin/claude-code"))
    lines += ["101 77 /opt/tools/bin/claude-code --print --output-format stream-json",
              "102 77 claude-code --print -p hi",
              "103 77 /usr/bin/vim notes.txt",
              "104 99 /opt/tools/bin/claude-code --print"]          # 别的进程组，不动
    assert agent.kill_leftovers({"pgid": 77}) == [101, 102]
    assert killed == [101, 102]


def test_plain_claude_still_matches(engine, reconfigure, ps):
    lines, killed = ps
    reconfigure(claude=_claude("claude"))
    lines += ["201 55 claude --print -p x", "202 55 /usr/local/bin/claude --print", "203 55 claude doctor"]
    assert agent.kill_leftovers({"pid": 55}) == [201, 202]


def test_cli_path_with_spaces_is_recognised(engine, reconfigure, ps):
    lines, killed = ps
    reconfigure(claude=_claude("/Applications/AI Tools/claude"))
    lines += ["301 66 /Applications/AI Tools/claude --print --output-format stream-json",
              "302 66 /Applications/AI Tools/claude doctor",
              "303 66 /Applications/AI Toolsx/bin --print",
              "304 66 /usr/local/bin/claude --print -p x"]                 # 同名文件，按文件名也认
    assert agent.kill_leftovers({"pgid": 66}) == [301, 304]

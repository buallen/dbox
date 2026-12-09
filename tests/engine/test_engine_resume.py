"""Interrupted runs resume once; the soft stop leaves no orphans (ported from test_dbox_resume)."""
from __future__ import annotations

import copy
import os
import stat
import subprocess
import threading
import time

import pytest

from dbox import config as config_mod
from dbox.engine import agent as AG
from dbox.engine import core as CORE


def _run(item, instr, status='failed', error=None, parent=None):
    rid = AG.run_create(item, instr, 'p', CORE.ts(), parent=parent)
    AG.run_update(rid, status=status, error=error, finished_at=CORE.ts())
    return AG.run_get(rid)


@pytest.fixture
def launched(monkeypatch):
    with CORE.locked():
        CORE.save({'items': [{'id': 'D1', 'title': 't', 'status': 'todo', 'priority': 'P1', 'history': [], 'created': CORE.ts()},
                             {'id': 'D2', 'title': 'u', 'status': 'done', 'priority': 'P1', 'history': [], 'created': CORE.ts()}],
                   'next_id': 3})
    out = []
    monkeypatch.setattr(AG, 'launch_run', lambda rid, *a, **k: out.append(rid))
    return out


def test_markers():
    assert AG.interrupted(AG.SOFT_STOP_TEXT)
    assert AG.interrupted('执行进程已经退出却没写回结果（多半是超时被杀或机器休眠），可以按 r 接着做')
    assert AG.interrupted('agent 进程结束但没有结果（退出码 143）')
    assert not AG.interrupted('结构化报告校验失败：缺 summary')
    assert not AG.interrupted('error_max_budget_usd: over')


def test_interrupted_run_resumes_once(launched):
    r = _run('D1', '修 X', error=AG.SOFT_STOP_TEXT)
    started = CORE.resume_interrupted()
    assert len(started) == 1 and launched == started
    child = AG.run_get(started[0])
    assert child['instruction'].startswith(AG.AUTO_RESUME_TAG)
    assert child['parent_run'] == r['id'] and '修 X' in child['instruction']
    assert AG.run_get(r['id'])['consumed'] == 1
    AG.run_update(started[0], status='running', pid=os.getpid())
    assert CORE.resume_interrupted() == []                     # no second resume
    AG.run_update(started[0], status='failed', error=AG.SOFT_STOP_TEXT, finished_at=CORE.ts())
    assert CORE.resume_interrupted() == []                     # the resumed segment broke too -> left to me
    assert any('自动续跑一次' in h['note'] for h in CORE.load()['items'][0]['history'])


def test_not_resumed(launched):
    _run('D1', '修 X', error='结构化报告校验失败：缺 summary')            # a real failure
    _run('D1', AG.BOT_PREFIX + '）看看', error=AG.SOFT_STOP_TEXT)          # a bot read-only check
    _run('D2', '修 Y', error=AG.SOFT_STOP_TEXT)                            # the item is closed
    assert CORE.resume_interrupted() == []


def test_already_restarted_by_me(launched):
    _run('D1', '修 X', error=AG.SOFT_STOP_TEXT)
    _run('D1', '另一件事', status='done')                                 # I started another run since
    assert CORE.resume_interrupted() == []


def test_chain_depth_counts_resume():
    a = _run('D1', '原始', status='done')
    b = _run('D1', '（自动接续第 1 次，原始指令见下）x', status='done', parent=a['id'])
    c = _run('D1', AG.AUTO_RESUME_TAG + '，接 run 2）y', status='done', parent=b['id'])
    assert AG.auto_chain_depth(c) == 2


def test_stop_tree_leaves_no_orphans():
    p = subprocess.Popen(['/bin/sh', '-c', 'sleep 300 & sleep 300 & wait'])
    time.sleep(0.5)
    kids = AG._descendants(p.pid)
    assert len(kids) >= 2
    AG.stop_tree(p.pid, grace=5)
    p.wait(timeout=10)
    for k in kids:
        with pytest.raises(ProcessLookupError):
            os.kill(k, 0)


def test_kill_leftovers_by_group(reconfigure):
    claude = copy.deepcopy(config_mod.DEFAULTS["claude"])
    claude["cli"] = "claude"                 # 测试默认把 [claude] cli 指到 false；这里按真实配置认 claude
    reconfigure(claude=claude)
    a = subprocess.Popen(['/bin/bash', '-c', 'exec -a "claude --print fake" sleep 300'], start_new_session=True)
    b = subprocess.Popen(['/bin/bash', '-c', 'exec -a "claude --print fake" sleep 300'], start_new_session=True)
    c = subprocess.Popen(['/bin/bash', '-c', 'exec -a "claude --print other" sleep 300'], start_new_session=True)
    try:
        time.sleep(0.5)
        hit = AG.kill_leftovers({'id': 4242, 'pid': 999999, 'pgid': a.pid}) + AG.kill_leftovers({'id': 1, 'pid': b.pid})
        assert sorted(hit) == sorted([a.pid, b.pid])
        for p in (a, b):
            p.wait(timeout=15)
        assert c.poll() is None                                # an unrelated claude is left alone
        assert AG.kill_leftovers({'id': 2, 'pid': None}) == []
    finally:
        for p in (a, b, c):
            p.kill()


def test_guard_kills_whole_group(tmp_path):
    """The outer watchdog takes the children with it when it fires."""
    pidfile = tmp_path / 'grand.pid'
    p = subprocess.Popen(['/usr/bin/perl', '-e', AG._RUN_GUARD_PL, '2', '/bin/sh', '-c',
                          f'sleep 300 & echo $! > {pidfile}; wait'], start_new_session=True)
    p.wait(timeout=30)
    grand = int(pidfile.read_text())
    time.sleep(0.5)
    with pytest.raises(ProcessLookupError):
        os.kill(grand, 0)


def test_soft_stop_returns_marker_kills_the_group_and_is_resumable(tmp_path, monkeypatch, reconfigure):
    """Edge case 5: past the soft limit the run stops itself, takes every child with it,
    records SOFT_STOP_TEXT and stays eligible for one automatic resume."""
    pidfile = tmp_path / 'child.pid'
    fake = tmp_path / 'fake-claude'
    fake.write_text(f'#!/bin/sh\nsleep 300 &\necho $! > {pidfile}\nsleep 300\n')
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    reconfigure(claude={**copy.deepcopy(config_mod.DEFAULTS['claude']), 'cli': str(fake)})
    monkeypatch.setattr(AG, 'pick_run_effort', lambda instr: ('high', 'test'))
    real_timer = threading.Timer
    monkeypatch.setattr(AG.threading, 'Timer', lambda interval, fn: real_timer(1.0, fn))   # the 55 min limit, in 1 s
    rid = AG.run_create('D1', '修 X', 'p', CORE.ts())
    report, err = AG.execute_run(rid, CORE.ts)
    assert report is None and err == AG.SOFT_STOP_TEXT
    r = AG.run_get(rid)
    assert r['status'] == 'failed' and r['error'] == AG.SOFT_STOP_TEXT
    child = int(pidfile.read_text())
    time.sleep(0.3)
    with pytest.raises(ProcessLookupError):
        os.kill(child, 0)
    assert AG.resume_eligible(r)

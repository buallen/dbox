"""Lark card replies run right away (no confirmation card); 「停止」 stops running agents and reports impact."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from unittest import mock

import pytest

from dbox.engine import agent as AG
from dbox.engine import core as CORE
from dbox.engine import larkd as LARK
from dbox.engine import sendguard as SG

O1 = {'label': '回甲：24 号可以', 'actions': [{'type': 'reply', 'text': '24 号可以'}]}
O2 = {'label': '记一笔', 'actions': [{'type': 'note', 'text': '再看看'}]}


@pytest.fixture
def lark(monkeypatch):
    db = CORE.load()
    db['items'].append({'id': 'D1', 'title': '回甲', 'status': 'waiting', 'priority': 'P1', 'next': '',
                        'created': CORE.ts(), 'history': []})
    CORE.save(db)
    said, ran = [], []
    monkeypatch.setattr(LARK, 'reply_text', lambda mid, t, *a: said.append(t))
    monkeypatch.setattr(LARK, 'reply_card', lambda *a: pytest.fail('no card should be sent'))
    monkeypatch.setattr(LARK, 'patch_card', lambda mid, c: None)
    monkeypatch.setattr(LARK, 'item_of_thread', lambda ag, root: 'D1' if root else None)
    monkeypatch.setattr(LARK, 'latest_card', lambda ag, iid: (7, 'om_card'))
    monkeypatch.setattr(LARK, 'gen_by_id', lambda ag, gid: {'options': [O1, O2]})
    monkeypatch.setattr(AG, 'cache_get', lambda iid, b: {'gid': 7})

    def fake_exec(core, ag, iid, o, origin=None, manual=False, surface='Lark'):
        ran.append((o['label'], origin, manual))
        return True, f"已执行：{o['label']}"
    monkeypatch.setattr(LARK, 'execute', fake_exec)
    return said, ran


def test_number_runs_the_option_directly(lark):
    said, ran = lark
    LARK.handle(CORE, AG, 'om_me', '1', root='om_card')
    assert ran == [('回甲：24 号可以', None, False)]
    assert said == ['✓ 已执行：回甲：24 号可以']


def test_free_text_single_reading_runs_directly(lark, monkeypatch):
    said, ran = lark
    monkeypatch.setattr(AG, 'others_text', lambda *a: ('', []))
    monkeypatch.setattr(AG, 'interpret', lambda *a, **k: ({'options': [O2]}, None))
    LARK.handle(CORE, AG, 'om_me', '先记一笔', root='om_card')
    assert ran == [('记一笔', '先记一笔', False)] and said[-1].startswith('✓')


def test_two_readings_ask_once_then_number_picks_one(lark, monkeypatch):
    said, ran = lark
    monkeypatch.setattr(AG, 'others_text', lambda *a: ('', []))
    monkeypatch.setattr(AG, 'interpret', lambda *a, **k: ({'options': [O1, O2]}, None))
    LARK.handle(CORE, AG, 'om_me', '回他一下', root='om_card')
    assert ran == [] and '两种理解' in said[-1] and '24 号可以' in said[-1]
    LARK.handle(CORE, AG, 'om_me', '2', root='om_card')
    assert ran == [('记一笔', '回他一下', False)]
    LARK.handle(CORE, AG, 'om_me', '2', root='om_card')       # the choice is used up: back to the card's options
    assert ran[-1] == ('记一笔', None, False)


def test_external_chat_draft_then_already_sent(lark, monkeypatch):
    said, ran = lark
    calls = []

    def ext(core, ag, iid, o, origin=None, manual=False, surface='Lark'):
        calls.append(manual)
        return (True, '已执行') if manual else (False, 'EXTERNAL:外部群')
    monkeypatch.setattr(LARK, 'execute', ext)
    LARK.handle(CORE, AG, 'om_me', '1', root='om_card')
    assert '回「已发」' in said[-2] and said[-1] == '24 号可以'
    LARK.handle(CORE, AG, 'om_me', '已发', root='om_card')
    assert calls == [False, True] and said[-1].startswith('✓')


def runner(rid):
    """A stand-in runner whose command line carries 「exec-run <id>」, like the real one."""
    p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)', 'exec-run', str(rid)], start_new_session=True)
    threading.Thread(target=p.wait, daemon=True).start()
    return p


def test_stop_words():
    assert LARK.STOP_MSG.match('停止') and LARK.STOP_MSG.match('D52 停止') and LARK.STOP_MSG.match('stop')
    assert not LARK.STOP_MSG.match('停止发券') and not LARK.STOP_MSG.match('先停一下再说')


def test_stop_kills_the_run_and_reports_impact(lark):
    said, _ = lark
    rid = AG.run_create('D1', '把券发到生产', 'p', '2026-01-01 00:00')
    p = runner(rid)
    AG.run_update(rid, status='running', pid=p.pid, pgid=p.pid)
    r = AG.run_get(rid)
    steps = [('Bash', {'command': 'git status'}), ('Edit', {'file_path': '/repo/a.py'}),
             ('Bash', {'command': 'git push origin feat/x'}), ('mcp__lark__send_message', {'text': 'hi'})]
    with open(r['log_path'], 'w') as f:
        for name, inp in steps:
            f.write(json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'name': name, 'input': inp}]}}) + '\n')
    SG.settle(SG.reserve('chat:oc_1', '已上线', 'D1', str(rid), 'api'), True)

    t0 = time.time()
    LARK.handle(CORE, AG, 'om_me', '停止', root='om_card')
    assert time.time() - t0 < 10
    time.sleep(0.2)
    with pytest.raises(ProcessLookupError):
        os.kill(p.pid, 0)
    r = AG.run_get(rid)
    assert r['status'] == 'failed' and r['error'] == AG.STOPPED_TEXT and not AG.resume_eligible(r)
    out = said[-1]
    assert f'已停止 D1 run {rid}' in out and '做了 4 步' in out
    assert '推送代码（git push）' in out and 'mcp__lark__send_message' in out and '发出消息 → chat:oc_1' in out
    assert '改文件 /repo/a.py' in out and 'git status' in out          # read-only step shows only in the trail
    it = CORE.find(CORE.load(), 'D1')
    assert it['status'] == 'todo' and it['unread'] and '已停止 run' in it['history'][-1]['note']
    LARK.handle(CORE, AG, 'om_me', '停止', root='om_card')
    assert said[-1] == 'D1 没有正在执行的任务。'


def test_stop_never_kills_a_process_that_is_not_the_run(lark):
    said, _ = lark
    rid = AG.run_create('D1', '跑一下', 'p', '2026-01-01 00:00')
    other = subprocess.Popen(['sleep', '60'], start_new_session=True)        # pid reused by someone else
    threading.Thread(target=other.wait, daemon=True).start()
    AG.run_update(rid, status='running', pid=other.pid, pgid=other.pid)
    try:
        LARK.handle(CORE, AG, 'om_me', '停止', root='om_card')
        os.kill(other.pid, 0)                                               # still alive
        assert AG.run_get(rid)['error'] == AG.STOPPED_TEXT and f'已停止 D1 run {rid}' in said[-1]
    finally:
        other.kill()


def test_a_stopped_queued_run_is_never_launched(lark):
    rid = AG.run_create('D1', '跑一下', 'p', '2026-01-01 00:00')
    assert AG.stop_run(AG.run_get(rid)) is True
    assert AG.launch_run(rid) is None and AG.run_get(rid)['status'] == 'failed'
    assert not AG.run_update_unless_stopped(rid, status='running')
    assert AG.stop_run(AG.run_get(rid)) is False                           # already over: nothing to do


def test_stop_in_an_unknown_thread_stops_nothing(lark, monkeypatch):
    said, _ = lark
    monkeypatch.setattr(LARK, 'item_of_thread', lambda ag, root: None)
    rid = AG.run_create('D1', '跑一下', 'p', '2026-01-01 00:00')
    LARK.handle(CORE, AG, 'om_me', '停止', root='om_other')
    assert '找不到这个话题对应的事项' in said[-1] and AG.run_get(rid)['status'] == 'queued'


def test_unpicked_readings_expire_when_a_new_decision_runs(lark, monkeypatch):
    said, ran = lark
    monkeypatch.setattr(AG, 'others_text', lambda *a: ('', []))
    monkeypatch.setattr(AG, 'interpret', lambda *a, **k: ({'options': [O2, O1]}, None))
    LARK.handle(CORE, AG, 'om_me', '回他一下', root='om_card')
    monkeypatch.setattr(AG, 'interpret', lambda *a, **k: ({'options': [O2]}, None))
    LARK.handle(CORE, AG, 'om_me', '还是记一笔', root='om_card')
    LARK.handle(CORE, AG, 'om_me', '1', root='om_card')
    assert ran[-1] == ('回甲：24 号可以', None, False)                     # the card's option 1, not the old reading


@pytest.mark.parametrize('cmd,hit', [
    ('git -C /repo push origin x', '推送代码'), ('git --no-pager push', '推送代码'),
    ('kubectl -n prod apply -f a.yaml', 'K8s 变更'), ('curl -s https://x/api -d @body.json', 'HTTP 写请求'),
    ("gh api repos/o/r/issues -f title=x", 'GitHub 写操作'), ('git -C /repo status', None),
    ('curl -s https://x/api', None), ('kubectl -n prod get pods', None)])
def test_impact_patterns(cmd, hit):
    got = next((lab for pat, lab in AG._EXTERNAL_CMDS if __import__('re').search(pat, cmd)), None)
    assert (hit in got) if hit else got is None


def test_mcp_write_detection():
    assert AG._mcp_writes('mcp__lark__send_message') and AG._mcp_writes('mcp__grafana__update_dashboard')
    assert not AG._mcp_writes('mcp__x__list_assets') and not AG._mcp_writes('mcp__x__get_dataset')


def test_unverifiable_stop_is_reported_as_such(lark, monkeypatch):
    said, _ = lark
    rid = AG.run_create('D1', '跑一下', 'p', '2026-01-01 00:00')
    monkeypatch.setattr(AG, '_our_groups', lambda r: None)               # ps failed
    LARK.handle(CORE, AG, 'om_me', '停止', root='om_card')
    assert '没能确认进程已退出' in said[-1] and AG.run_get(rid)['error'] == AG.STOPPED_TEXT


def test_failed_interpret_keeps_the_draft_waiting_for_already_sent(lark, monkeypatch):
    said, ran = lark
    monkeypatch.setattr(LARK, 'execute', lambda *a, manual=False, **k: (True, '已执行') if manual else (False, 'EXTERNAL:外部群'))
    LARK.handle(CORE, AG, 'om_me', '1', root='om_card')
    monkeypatch.setattr(AG, 'others_text', lambda *a: ('', []))
    monkeypatch.setattr(AG, 'interpret', lambda *a, **k: (None, '看不懂'))
    LARK.handle(CORE, AG, 'om_me', '稍等', root='om_card')
    LARK.handle(CORE, AG, 'om_me', '已发', root='om_card')
    assert said[-1].startswith('✓')


def test_failed_choice_can_be_retried_with_the_same_number(lark, monkeypatch):
    said, ran = lark
    monkeypatch.setattr(AG, 'others_text', lambda *a: ('', []))
    monkeypatch.setattr(AG, 'interpret', lambda *a, **k: ({'options': [O2, O1]}, None))
    LARK.handle(CORE, AG, 'om_me', '回他一下', root='om_card')
    monkeypatch.setattr(LARK, 'execute', lambda *a, **k: (False, '发送失败'))
    LARK.handle(CORE, AG, 'om_me', '2', root='om_card')
    assert said[-1].startswith('✗')
    monkeypatch.setattr(LARK, 'execute', lambda core, ag, iid, o, origin=None, manual=False, surface='Lark': (ran.append(o['label']) or True, 'ok'))
    LARK.handle(CORE, AG, 'om_me', '2', root='om_card')
    assert ran[-1] == '回甲：24 号可以'                                   # reading 2, not card option 2


def test_already_sent_in_an_unknown_thread_touches_no_other_item(lark, monkeypatch):
    said, _ = lark
    monkeypatch.setattr(LARK, 'execute', lambda *a, manual=False, **k: (True, '已执行') if manual else (False, 'EXTERNAL:外部群'))
    LARK.handle(CORE, AG, 'om_me', '1', root='om_card')
    monkeypatch.setattr(LARK, 'item_of_thread', lambda ag, root: None)
    LARK.handle(CORE, AG, 'om_me', '已发', root='om_other')
    assert said[-1] == '没有等你自己发出的草稿。'


def test_failed_multi_reply_choice_is_not_offered_again(lark, monkeypatch):
    said, ran = lark
    two = {'label': '两边都回', 'actions': [{'type': 'reply', 'text': 'a'}, {'type': 'reply', 'text': 'b', 'item': 'D9'}]}
    monkeypatch.setattr(AG, 'others_text', lambda *a: ('', []))
    monkeypatch.setattr(AG, 'interpret', lambda *a, **k: ({'options': [O2, two]}, None))
    LARK.handle(CORE, AG, 'om_me', '两边回一下', root='om_card')
    monkeypatch.setattr(LARK, 'execute', lambda *a, **k: (False, '发送失败，其余动作也没执行：x'))
    LARK.handle(CORE, AG, 'om_me', '2', root='om_card')
    assert LARK._open_pending(AG, 'D1') is None                          # the first reply may be out: no retry


def test_stop_waits_briefly_after_sigkill(monkeypatch):
    seq = iter([{5}, {5}, set()])
    monkeypatch.setattr(AG, '_our_groups', lambda r: next(seq, set()))
    monkeypatch.setattr(AG.os, 'killpg', lambda g, s: None)
    monkeypatch.setattr(AG.subprocess, 'run', lambda *a, **k: type('R', (), {'stdout': ''})())
    monkeypatch.setattr(AG.time, 'sleep', lambda s: None)
    rid = AG.run_create('D1', '跑一下', 'p', '2026-01-01 00:00')
    AG.run_update(rid, status='running')
    assert AG.stop_run(AG.run_get(rid)) is True

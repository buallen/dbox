"""One thread watched by several items; the send ledger; one bucket rule (ported from test_dbox_shared_thread)."""
from __future__ import annotations

import os
import time
from unittest import mock

import pytest

from dbox import bucket as bucket_mod
from dbox.engine import agent as AG
from dbox.engine import conf
from dbox.engine import core as CORE
from dbox.engine import sendguard as SG


def _msg(i, who, t, kan=False, named=False):
    return {'id': f'om_{i}', 'time': t, 'who': who, 'kan': kan, 'named': named, 'text': f'msg {i}'}


def _db(second_status='snoozed'):
    w = {'type': 'lark_thread', 'thread': 'omt_1', 'label': '迁移话题'}
    return {'items': [
        {'id': 'D38', 'title': '第一批切换', 'status': 'waiting', 'priority': 'P1', 'history': [], 'watch': [dict(w)],
         'created': '2026-12-08 10:00', 'next': '等 Bob'},
        {'id': 'D39', 'title': '删除修复', 'status': second_status, 'snooze_until': '2099-01-01 00:00', 'priority': 'P1',
         'history': [], 'watch': [dict(w)], 'created': '2026-12-08 11:00'},
    ], 'next_id': 40}


@pytest.fixture
def no_discover(monkeypatch):
    monkeypatch.setenv('DBOX_NO_DISCOVER', '1')


def _route_with(routed):
    def fake_route(label, items, m, known, others=()):
        return ({k: routed.get(k, 'none') for k in m}, [], None, [])
    return fake_route


def test_messages_routed_one_item_each(no_discover):
    db = _db()
    msgs = [_msg(1, 'Bob', '2026-12-09 09:00')]
    routed = {'om_1': 'D38'}
    with mock.patch.object(CORE, 'check_lark_thread', return_value=(msgs, None)), \
            mock.patch.object(AG, '_route_one', side_effect=_route_with(routed)):
        CORE.refresh(db, quiet=True)                         # first pass: baseline only
        msgs.append(_msg(2, 'Bob', '2026-12-09 10:50', named=True))
        routed['om_2'] = 'D38'
        changed = CORE.refresh(db, quiet=True)
    by = {i['id']: i for i in db['items']}
    assert 'D38' in changed and 'D39' not in changed        # a message that isn't its own doesn't wake it
    assert by['D38']['status'] == 'todo'
    assert by['D39']['status'] == 'snoozed'
    assert by['D39']['watch_state']['lark_thread:omt_1'].get('routed')


def test_named_message_wakes_my_snoozed_item(no_discover):
    db = _db()
    msgs = [_msg(1, 'Bob', '2026-12-09 09:00')]
    routed = {'om_1': 'D39'}
    with mock.patch.object(CORE, 'check_lark_thread', return_value=(msgs, None)), \
            mock.patch.object(AG, '_route_one', side_effect=_route_with(routed)):
        CORE.refresh(db, quiet=True)
        msgs.append(_msg(2, 'Bob', '2026-12-09 10:10', named=True))
        routed['om_2'] = 'D39'
        CORE.refresh(db, quiet=True)
    assert next(i for i in db['items'] if i['id'] == 'D39')['status'] == 'todo'


def test_new_item_from_shared_thread_watches_thread(no_discover):
    db = _db()
    new = [{'key': 'a', 'title': '等对方书面确认', 'kind': '跟进', 'status': 'waiting', 'priority': 'P1',
            'context': 'c', 'next': '等 Carol 带回答复'}]
    with mock.patch.object(CORE, 'check_lark_thread', return_value=([_msg(1, 'Carol', '2026-12-09 09:00')], None)), \
            mock.patch.object(AG, '_route_one', side_effect=lambda *a, **k: ({'om_1': 'new:a'}, new, None, [])):
        CORE.refresh(db, quiet=True)
    n = db['items'][-1]
    assert n['watch'] == [{'type': 'lark_thread', 'thread': 'omt_1', 'label': '迁移话题'}]
    assert n['status'] == 'waiting'


def test_parse_sends(tmp_path):
    assert SG.parse_sends("cd /tmp && lark-cli im +messages-send --chat-id oc_1 --text '你好 Carol' --as user") == \
        [('chat:oc_1', '你好 Carol', 'lark-cli')]
    assert SG.parse_sends('lark-cli im +messages-reply --message-id om_9 --markdown "**ok**" --reply-in-thread') == \
        [('msg:om_9', '**ok**', 'lark-cli')]
    assert SG.parse_sends('lark-cli im +messages-send --chat-id oc_1 --text hi --dry-run') == []
    assert SG.parse_sends('lark-cli im +chat-messages-list --chat-id oc_1') == []
    f = tmp_path / 'm.txt'
    f.write_text('文件里的正文')
    assert SG.parse_sends(f'lark-cli im +messages-send --user-id ou_1 --text "$(cat {f})"') == \
        [('user:ou_1', '文件里的正文', 'lark-cli')]


def test_same_text_blocked_24h_even_with_again():
    """Edge case 4: the same text to the same target inside 24 h is always blocked."""
    SG.settle(SG.reserve('user:ou_e', '请确认 v1 已开通。', 'D02', '875'), True)
    ok, why = SG.check('user:ou_e', '请确认 v1 已开通', 'D02', '876', again=True)     # punctuation doesn't matter
    assert not ok and 'run 875' in why
    ok, why = SG.check('user:ou_e', '请确认 v1 已开通。', 'D02', '875')               # not even inside the same run
    assert not ok


def test_other_run_recent_needs_confirm():
    SG.settle(SG.reserve('user:ou_e', '第一条', 'D02', '875'), True)
    ok, why = SG.check('user:ou_e', '换个说法再问一次', 'D02', '876')
    assert not ok and SG.AGAIN in why
    assert SG.check('user:ou_e', '换个说法再问一次', 'D02', '876', again=True)[0]
    assert SG.check('user:ou_e', '同一次执行里的第二条', 'D02', '875')[0]        # one run may send several
    assert SG.check('user:ou_x', '别的对象', 'D02', '876')[0]


def test_old_sends_and_failed_pending_do_not_block():
    SG.settle(SG.reserve('chat:oc_1', '三小时前', 'D1', '1', now=time.time() - 3 * 3600), True)
    assert SG.check('chat:oc_1', '新的一条', 'D1', '2')[0]
    rid = SG.reserve('chat:oc_2', '没发出去', 'D1', '3')
    SG.settle(rid, False)
    assert SG.check('chat:oc_2', '没发出去', 'D1', '4')[0]


def test_my_reply_path_goes_through_the_ledger():
    tgt = {'mid': 'om_77', 'label': 'x'}
    with mock.patch.object(CORE, '_send_reply_any', return_value=(True, 'om_new', 'api')) as real:
        assert CORE.send_reply_any(tgt, '收到，今天处理')[0]
        ok, why, via = CORE.send_reply_any(tgt, '收到，今天处理')
        # the same text already confirmed sent: not sent again, but the reply counts as done so the run goes on
        assert (ok, via) == (True, 'already')
        assert '没有重发' in why
        ok, why, via = CORE.send_reply_any(tgt, '收到，今天处理（改了一点）')   # other text: the "just sent" rule decides
    assert real.call_count == (2 if ok else 1)


def test_same_rule_as_tui():
    items = [{'id': 'D1', 'status': 'todo', 'history': []},
             {'id': 'D2', 'status': 'waiting', 'history': [],
              'watch_state': {'k': {'recent': [{'time': '2026-12-09 10:00', 'who': 'Carol', 'kan': False}]}}},
             {'id': 'D3', 'status': 'waiting', 'history': []},
             {'id': 'D4', 'status': 'waiting', 'history': [],
              'watch_state': {'k': {'recent': [{'time': '2026-12-09 10:00', 'who': '我', 'mine': True}]}}},
             {'id': 'D5', 'status': 'waiting', 'history': [],          # edge case 1: stored legacy data
              'watch_state': {'k': {'recent': [{'time': '2026-12-09 10:00', 'who': 'Kan', 'kan': True}]}}}]
    rid = AG.run_create('D1', 'x', 'p', CORE.ts())
    AG.run_update(rid, status='running', pid=os.getpid())
    assert AG.buckets(items) == {'D1': 'running', 'D2': 'todo', 'D3': 'waiting', 'D4': 'waiting', 'D5': 'waiting'}
    assert AG.bucket_mod() is bucket_mod


def test_parse_sends_recognises_the_configured_lark_cli(reconfigure):
    """[lark] cli may be an absolute path or a renamed wrapper: its sends must hit the ledger too."""
    st = reconfigure(lark={**conf.S.cfg['lark'], 'cli': '/opt/tools/bin/lark-wrapper'})
    assert st.lark_cli == '/opt/tools/bin/lark-wrapper'
    want = [('chat:oc_1', 'hi', 'lark-cli')]
    assert SG.parse_sends('lark-wrapper im +messages-send --chat-id oc_1 --text hi') == want
    assert SG.parse_sends('/opt/tools/bin/lark-wrapper im +messages-send --chat-id oc_1 --text hi') == want
    assert SG.parse_sends('lark-cli im +messages-send --chat-id oc_1 --text hi') == want    # the stock name still counts
    assert SG.parse_sends('other-cli im +messages-send --chat-id oc_1 --text hi') == []

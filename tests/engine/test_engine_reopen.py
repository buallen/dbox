"""A new message from the other side reopens a closed / waiting / snoozed item
(ported from test_dbox_reopen_ended: 7 routing cases + 3 refresh cases)."""
from __future__ import annotations

from unittest import mock

from dbox.engine import agent as A
from dbox.engine import core as D


def msg(mid, t, who='Bob', kan=False, named=False, text='x', **flags):
    return {'id': mid, 'time': t, 'who': who, 'kan': kan, 'named': named, 'text': text, **flags}


def _db(status='done'):
    return {'items': [{'id': 'D48', 'status': status, 'title': '回 Bob 窗口和执行人', 'history': [],
                       'snooze_until': '2026-12-20 10:00'}]}


def test_new_message_reopens_closed_item():
    db = _db()
    msgs = {'m1': msg('m1', '2026-12-09 14:31', named=True, text='Ada，请帮忙确认负责人和执行窗口')}
    notes = A.reopen_ended(db, {'m1': 'D48'}, msgs, 'Bob 私聊', '2026-12-09 14:37')
    it = db['items'][0]
    assert (it['status'], it['unread']) == ('todo', True)
    assert '已关闭 → 轮到我' in it['history'][-1]['note']
    assert notes


def test_waiting_and_snoozed_reopen_on_any_new_message():
    for st, word in (('waiting', '等对方'), ('snoozed', '暂缓')):
        db = _db(st)
        A.reopen_ended(db, {'m1': 'D48'}, {'m1': msg('m1', '2026-12-09 14:31', text='好的')}, 'g', 'now')
        it = db['items'][0]
        assert it['status'] == 'todo', st
        assert 'snooze_until' not in it
        assert f'{word} → 轮到我' in it['history'][-1]['note']


def test_archived_stays():
    db = _db('archived')
    A.reopen_ended(db, {'m1': 'D48'}, {'m1': msg('m1', 't', named=True)}, 'g', 'now')
    assert db['items'][0]['status'] == 'archived'


def test_my_own_message_does_not_reopen():
    for flags in ({'kan': True}, {'mine': True}, {'me': True}):
        db = _db()
        A.reopen_ended(db, {'m1': 'D48'}, {'m1': msg('m1', 't', who='Ada', **flags)}, 'g', 'now')
        assert db['items'][0]['status'] == 'done', flags


def test_already_replied_after_does_not_reopen():
    for flags in ({'kan': True}, {'mine': True}):
        db = _db()
        msgs = {'m1': msg('m1', '2026-12-09 14:31', named=True), 'm2': msg('m2', '2026-12-09 14:50', who='Ada', **flags)}
        A.reopen_ended(db, {'m1': 'D48', 'm2': 'D48'}, msgs, 'g', 'now')
        assert db['items'][0]['status'] == 'done', flags


def test_message_before_my_last_action_does_not_reopen():
    db = _db()
    db['items'][0]['history'] = [{'at': '2026-12-09 12:42', 'by': 'kan', 'note': '关闭'}]
    A.reopen_ended(db, {'m1': 'D48'}, {'m1': msg('m1', '2026-12-09 09:44', named=True)}, 'g', 'now')
    assert db['items'][0]['status'] == 'done'


def test_route_one_ignores_old_messages():
    msgs = {'m1': msg('m1', '2026-12-09 14:31'), 'old': msg('old', '2026-12-09 11:00')}
    res = {'routes': [{'message_id': 'm1', 'item_id': 'D48'}, {'message_id': 'old', 'item_id': 'D48'}], 'new_items': []}
    with mock.patch.object(A, 'call_claude', return_value=(res, None)):
        out, _, err, _ = A._route_one('Bob 私聊', [], msgs, {'old': 'D29'}, [{'id': 'D48', 'status': 'done', 'title': 't'}])
    assert err is None
    assert out == {'m1': 'D48'}


def _it(status, acted='2026-12-09 10:00'):
    return {'id': 'D1', 'status': status, 'snooze_until': '2026-12-20 10:00', 'history': [{'at': acted, 'by': 'kan'}],
            'watch_state': {'lark_chat:oc_x': {'fp': 'old'}}}


def _snap(t='2026-12-09 11:00', named=False):
    return {'fp': 'new', 'ball_in_my_court': True,
            'recent': [{'time': t, 'who': 'Dave', 'kan': False, 'named': named, 'text': '好了'}]}


def test_manual_snooze_wakes_on_plain_reply():
    for st in ('snoozed', 'waiting'):
        it = _it(st)
        D._apply_snap(it, 'lark_chat:oc_x', {'type': 'lark_chat', 'chat': 'oc_x'}, _snap(), [])
        assert it['status'] == 'todo', st
        assert 'snooze_until' not in it


def test_reply_seen_before_you_snoozed_does_not_wake():
    it = _it('snoozed', acted='2026-12-09 12:00')
    D._apply_snap(it, 'lark_chat:oc_x', {'type': 'lark_chat', 'chat': 'oc_x'}, _snap('2026-12-09 11:00'), [])
    assert it['status'] == 'snoozed'


def test_claude_session_output_does_not_wake():
    """A Claude session is your own work: its new output is not the other side replying."""
    for st in ('snoozed', 'waiting'):
        it = _it(st)
        snap = dict(_snap(), recent=[{'time': '2026-12-09 16:20', 'who': 'Claude', 'kan': False, 'text': '好了'}])
        D._apply_snap(it, 'claude_session:s1', {'type': 'claude_session', 'sid': 's1'}, snap, [])
        assert it['status'] == st


def test_tracked_keys_include_every_snoozed_item():
    db = {'items': [{'id': 'D1', 'status': 'snoozed', 'watch': [{'type': 'lark_chat', 'chat': 'oc_x'}]},
                    {'id': 'D2', 'status': 'done', 'watch': [{'type': 'lark_chat', 'chat': 'oc_y'}]},
                    {'id': 'D3', 'status': 'waiting', 'watch': [{'no_type': 1}]}]}
    assert D._tracked_keys(db) == {('lark_chat', D.wkey({'type': 'lark_chat', 'chat': 'oc_x'}))}

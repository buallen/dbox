"""Executing an option: once the reply went out the other actions still run; on a
retry a reply already confirmed sent counts as done (ported from test_dbox_exec_retry)."""
from __future__ import annotations

import time
from unittest import mock

import pytest

from dbox.engine import core, larkd
from dbox.engine import sendguard as SG

OPT = {'label': '回 Bob 并改等对方', 'actions': [{'type': 'reply', 'text': '@Bob Lee Thanks. One more point'},
                                              {'type': 'status', 'to': 'waiting'},
                                              {'type': 'next', 'text': '等供应商回复'}]}


@pytest.fixture(autouse=True)
def _items():
    with core.locked():
        core.save({'items': [{'id': 'D1', 'title': 't', 'status': 'todo', 'priority': 'P1',
                              'history': [], 'created': core.ts()},
                             {'id': 'D2', 'title': 'u', 'status': 'waiting', 'priority': 'P1',
                              'history': [], 'created': core.ts()}], 'next_id': 3})
    # the real reply_target returns a new dict on every call (one shared mock object would hide the bug)
    with mock.patch.object(core, 'reply_target', side_effect=lambda it: {'mid': 'om_1', 'label': 'Tickets'}), \
            mock.patch.object(larkd.threading, 'Thread'), \
            mock.patch.object(core, '_send_reply_any', return_value=(True, 'om_sent', 'api')) as send:
        yield send


def _item(iid='D1'):
    return next(x for x in core.load()['items'] if x['id'] == iid)


def test_reply_to_own_item_finishes_other_actions(_items):
    ok, msg = larkd.execute(core, None, 'D1', OPT, surface='终端新版')
    assert ok, msg
    it = _item()
    assert it['status'] == 'waiting' and it['next'] == '等供应商回复'
    notes = [h['note'] for h in it['history']]
    assert any(n.startswith('已在 Lark 回复（om_sent）') for n in notes), notes
    assert _item('D2')['history'] == []


def test_retry_after_sent_counts_reply_done(_items):
    SG.settle(SG.reserve('msg:om_1', OPT['actions'][0]['text'], via='api'), True)
    ok, msg = larkd.execute(core, None, 'D1', OPT)
    assert ok, msg
    _items.assert_not_called()                              # not sent again
    it = _item()
    assert it['status'] == 'waiting'
    assert any('已发过同样的内容，没有重发' in h['note'] for h in it['history'])


def test_pending_or_other_text_still_blocks(_items):
    with SG._conn() as c:   # only reserved, never confirmed sent (pending): not "already sent"
        c.execute("INSERT INTO sends(at,target,h,text,state) VALUES (?,?,?,?, 'pending')",
                  (time.time(), 'msg:om_1', SG.text_hash(OPT['actions'][0]['text']), 'x'))
    ok, msg = larkd.execute(core, None, 'D1', OPT)
    assert not ok
    _items.assert_not_called()
    assert _item()['status'] == 'todo'


def test_cross_item_reply_still_noted_on_other_item(_items):
    opt = {'label': 'x', 'actions': [{'type': 'reply', 'text': 'hello', 'item': 'D2'}]}
    ok, msg = larkd.execute(core, None, 'D1', opt)
    assert ok, msg
    assert any('从 D1 回复了本话题' in h['note'] for h in _item('D2')['history'])


def test_sent_long_ago_still_blocks(_items):
    SG.settle(SG.reserve('msg:om_1', OPT['actions'][0]['text'], via='api', now=time.time() - 3600), True)
    ok, msg = larkd.execute(core, None, 'D1', OPT)
    assert not ok                                  # an hour-old identical text was not sent by this run
    _items.assert_not_called()


def test_reply_with_files_not_counted_done(_items):
    opt = {'label': 'x', 'actions': [{'type': 'reply', 'text': OPT['actions'][0]['text'], 'files': ['/tmp/a.csv']},
                                     {'type': 'status', 'to': 'waiting'}]}
    SG.settle(SG.reserve('msg:om_1', OPT['actions'][0]['text'], via='api'), True)
    ok, msg = larkd.execute(core, None, 'D1', opt)
    assert not ok                                  # the ledger only knows the text; the files may not have gone out
    assert _item()['status'] == 'todo'


def test_cross_item_deleted_meanwhile_keeps_own_status(_items):
    opt = {'label': 'x', 'actions': [{'type': 'reply', 'text': 'hello', 'item': 'D2'}, {'type': 'status', 'to': 'waiting'}]}
    real_load = core.load
    calls = {'n': 0}

    def load():
        calls['n'] += 1
        db = real_load()
        if calls['n'] > 1:                         # D2 is deleted after the reply went out
            db['items'] = [x for x in db['items'] if x['id'] != 'D2']
        return db
    with mock.patch.object(core, 'load', side_effect=load):
        ok, msg = larkd.execute(core, None, 'D1', opt)
    assert ok, msg
    it = _item()
    assert it['status'] == 'waiting'
    assert any('D2 已不存在' in h['note'] for h in it['history'])


def test_bad_action_after_sent_reply_keeps_the_rest(_items):
    """A reply already went out: one malformed action must not throw away the whole bookkeeping."""
    opt = {'label': 'x', 'actions': [OPT['actions'][0], {'type': 'status', 'to': 'bogus'}, {'type': 'priority'},
                                     {'type': 'next', 'text': '等供应商回复'}]}
    ok, msg = larkd.execute(core, None, 'D1', opt)
    assert ok, msg
    it = _item()
    assert it['next'] == '等供应商回复' and it['status'] == 'todo'
    notes = [h['note'] for h in it['history']]
    assert any(n.startswith('已在 Lark 回复（om_sent）') for n in notes), notes
    assert sum('没执行' in n for n in notes) == 2, notes


def test_own_item_deleted_meanwhile_does_not_raise(_items):
    opt = {'label': 'x', 'actions': [{'type': 'reply', 'text': 'hello', 'item': 'D2'}, {'type': 'status', 'to': 'waiting'}]}
    real_load = core.load
    calls = {'n': 0}

    def load():
        calls['n'] += 1
        db = real_load()
        if calls['n'] > 1:
            db['items'] = [x for x in db['items'] if x['id'] != 'D1']
        return db
    with mock.patch.object(core, 'load', side_effect=load):
        ok, msg = larkd.execute(core, None, 'D1', opt)
    assert ok and 'D1 已不存在' in msg
    assert any('从 D1 回复了本话题' in h['note'] for h in _item('D2')['history'])   # the other item still gets its note


def test_consume_failure_does_not_turn_success_into_failure(_items):
    ag = core.load_agent()
    with mock.patch.object(ag, 'consume_suggestions', side_effect=RuntimeError('db locked')):
        ok, msg = larkd.execute(core, ag, 'D1', OPT)
    assert ok, msg
    assert _item()['status'] == 'waiting'


def test_failed_actions_are_reported_and_surface_the_item(_items):
    """回复已发出、但有动作没执行：结果文字写明几个动作没执行、为什么；事项回到「轮到我」并标未读，
    整体仍算成功（回复已发，选项照旧算用过，不会重发）。"""
    opt = {'label': 'x', 'actions': [OPT['actions'][0], {'type': 'status', 'to': 'bogus'}, {'type': 'priority'},
                                     {'type': 'next', 'text': '等供应商回复'}]}
    ag = core.load_agent()
    with mock.patch.object(ag, 'consume_suggestions') as consumed:
        ok, msg = larkd.execute(core, ag, 'D2', opt)
    assert ok, msg
    assert '2 个动作没执行：' in msg and 'status' in msg and 'priority' in msg, msg
    consumed.assert_called_once()
    it = _item('D2')
    assert it['status'] == 'todo' and it['unread'] is True
    assert it['next'] == '等供应商回复'
    notes = [h['note'] for h in it['history']]
    assert sum(n.startswith('动作 ') and '没执行' in n for n in notes) == 2, notes
    assert any('等对方 → 轮到我' in n for n in notes), notes


def test_run_history_skips_an_item_deleted_after_launch(_items):
    """派出的 run 已经启动：之后事项被删，不能把整次执行报成失败。"""
    opt = {'label': 'x', 'actions': [{'type': 'run', 'text': '查一下日志'}]}
    ag = mock.Mock()
    ag.others_text.return_value = ('', [])
    ag.build_run_prompt.return_value = 'p'
    ag.run_create.return_value = 41
    ag.run_model.return_value = ''
    real_load = core.load
    calls = {'n': 0}

    def load():
        calls['n'] += 1
        db = real_load()
        if calls['n'] > 2:
            db['items'] = [x for x in db['items'] if x['id'] != 'D1']
        return db
    with mock.patch.object(core, 'load', side_effect=load):
        ok, msg = larkd.execute(core, ag, 'D1', opt)
    assert ok and 'run 41' in msg, msg
    ag.launch_run.assert_called_once_with(41)


def _watch_sent(text='@Bob Lee quick check: Go Live is still off', ago=900):
    """another run (e.g. a watcher) replied in the same thread a while ago, with different words"""
    SG.settle(SG.reserve('msg:om_1', text, item='D1', run='d1-watch', via='api', now=time.time() - ago), True)


def test_recent_send_by_other_run_blocks_once_with_what_was_sent(_items):
    _watch_sent()
    ok, msg = larkd.execute(core, None, 'D1', OPT, surface='终端新版')
    assert not ok
    _items.assert_not_called()
    assert 'Go Live is still off' in msg and '再选一次这个选项' in msg, msg
    assert 'DBOX_SEND_AGAIN' not in msg                    # nothing a person at the TUI can act on
    assert _item()['status'] == 'todo'


def test_reselecting_same_option_confirms_and_sends(_items):
    _watch_sent()
    assert not larkd.execute(core, None, 'D1', OPT)[0]
    ok, msg = larkd.execute(core, None, 'D1', OPT)
    assert ok, msg
    _items.assert_called_once()
    assert _item()['status'] == 'waiting'
    # sent now: picking it a third time does not send it again
    ok, msg = larkd.execute(core, None, 'D1', OPT)
    assert ok, msg
    _items.assert_called_once()
    assert any('已发过同样的内容，没有重发' in h['note'] for h in _item()['history'])


def test_reselect_after_confirm_window_blocks_again(_items):
    _watch_sent(ago=1800)
    text = OPT['actions'][0]['text']
    SG.mark_blocked('msg:om_1', text, now=time.time() - SG.CONFIRM_S - 5)
    assert not larkd.execute(core, None, 'D1', OPT)[0]
    _items.assert_not_called()


def test_confirm_is_per_text(_items):
    _watch_sent()
    assert not larkd.execute(core, None, 'D1', OPT)[0]
    other = {'label': 'y', 'actions': [{'type': 'reply', 'text': '@Bob Lee something else entirely'}]}
    assert not larkd.execute(core, None, 'D1', other)[0]   # blocked text A doesn't unlock text B
    _items.assert_not_called()


def test_blocked_marker_is_not_a_send(_items):
    text = OPT['actions'][0]['text']
    SG.mark_blocked('msg:om_1', text)
    assert SG.check('msg:om_1', text, run='9')[0]           # agent hook: a blocked marker is not "already sent"
    assert SG.sent_before('msg:om_1', text) is None


def test_agent_run_still_needs_send_again(_items, monkeypatch):
    _watch_sent()
    monkeypatch.setenv('DBOX_RUN_ID', '77')
    text = OPT['actions'][0]['text']
    SG.mark_blocked('msg:om_1', text)
    ok, why, via = core.send_reply_any({'mid': 'om_1'}, text)
    assert not ok and via == 'guard' and SG.AGAIN in why    # re-select confirmation is only for my own picks
    _items.assert_not_called()

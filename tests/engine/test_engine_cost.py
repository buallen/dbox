"""Cost controls: effort per run, and background pre-generation skips (ported from test_dbox_cost_controls)."""
from __future__ import annotations

from datetime import datetime
from unittest import mock

from dbox.engine import agent as ag


def test_bot_run_medium_without_call():
    with mock.patch.object(ag, 'call_claude') as cc:
        assert ag.pick_run_effort(ag.BOT_PREFIX + 'x')[0] == ag.BOT_RUN_EFFORT
        cc.assert_not_called()


def test_classifier_medium():
    with mock.patch.object(ag, 'call_claude', return_value=({'effort': 'medium', 'reason': '机械'}, None)):
        assert ag.pick_run_effort('改经办人')[0] == 'medium'


def test_failure_falls_back_to_high():
    with mock.patch.object(ag, 'call_claude', return_value=(None, 'agent 超时')):
        assert ag.pick_run_effort('修 bug')[0] == 'high'
    with mock.patch.object(ag, 'call_claude', return_value=({'effort': 'low', 'reason': ''}, None)):
        assert ag.pick_run_effort('修 bug')[0] == 'high'


def _gen(item, at):
    with ag._conn() as c:
        c.execute("INSERT INTO generations(item_id, basis_hash, kind, summary, situation, options_json, created_at) "
                  "VALUES (?, 'h', 'suggest', '', '', '[]', ?)", (item, at))


def test_running_item_skipped_even_without_gap():
    with ag._runs_conn() as c:
        c.execute("INSERT INTO runs(item_id, instruction, status) VALUES ('D1', 'x', 'running')")
    assert ag._pregen_skip('D1', datetime(2026, 12, 3, 15, 0), 0)


def test_recent_generation_skipped():
    _gen('D2', '2026-12-03 14:30')
    assert ag._pregen_skip('D2', datetime(2026, 12, 3, 15, 0), 60)
    assert not ag._pregen_skip('D2', datetime(2026, 12, 3, 15, 31), 60)
    assert not ag._pregen_skip('D2', datetime(2026, 12, 3, 15, 0), 0)


def test_never_generated_not_skipped():
    assert not ag._pregen_skip('D3', datetime(2026, 12, 3, 15, 0), 60)


def _consume_latest(item):
    with ag._conn() as c:
        c.execute("UPDATE generations SET consumed=1 WHERE id=(SELECT MAX(id) FROM generations WHERE item_id=?)", (item,))


def test_used_options_do_not_hold_back_new_ones():
    # options picked at 16:58, item pulled back to 轮到我 by a new message, refresh at 17:09
    _gen('D4', '2026-12-10 16:57')
    _consume_latest('D4')
    assert not ag._pregen_skip('D4', datetime(2026, 12, 10, 17, 9), 60)


def test_unused_options_still_respect_the_gap():
    _gen('D5', '2026-12-10 16:57')
    assert ag._pregen_skip('D5', datetime(2026, 12, 10, 17, 9), 60)


def test_used_cache_for_same_basis_is_not_a_hit():
    b = 'same-basis'
    with ag._conn() as c:
        c.execute("INSERT INTO generations(item_id, basis_hash, kind, summary, situation, options_json, created_at) "
                  "VALUES ('D6', ?, 'suggest', '', '', '[]', '2026-12-10 16:57')", (ag.bhash(b),))
    assert ag._unused_cached('D6', b)
    _consume_latest('D6')
    assert not ag._unused_cached('D6', b)


def test_reopened_item_gets_new_options_on_refresh():
    item = {'id': 'D7', 'title': 't', 'status': 'todo', 'priority': 'P1', 'history': [], 'unread': True,
            'next': '在话题里回报首单，然后关单'}
    core = mock.Mock()
    core.load.return_value = {'items': [item]}
    core.now.return_value = datetime(2026, 12, 10, 17, 9)
    core.reply_target.return_value = None
    with ag._conn() as c:
        c.execute("INSERT INTO generations(item_id, basis_hash, kind, summary, situation, options_json, created_at, consumed) "
                  "VALUES ('D7', ?, 'suggest', '', '', '[]', '2026-12-10 16:57', 1)", (ag.bhash(ag.basis(item)),))
    with mock.patch.object(ag, 'suggest', return_value=({'options': [{'label': 'x', 'actions': []}]}, None)) as sg, \
            mock.patch.object(ag, 'cache_put'), mock.patch.object(ag, 'apply_digest'), \
            mock.patch.object(ag, 'others_text', return_value=('', None)), \
            mock.patch.object(ag, 'buckets', return_value={'D7': 'todo'}):
        ok, n, errs = ag.pregenerate(core)
    assert (ok, n, errs) == (1, 1, [])
    sg.assert_called_once()


# ---- 12-10：界面上没可选选项的事项先在「执行中」等，预生成要尽快给它们出 ----

def _gen_opts(item, at, consumed=0):
    with ag._conn() as c:
        c.execute("INSERT INTO generations(item_id, basis_hash, kind, summary, situation, options_json, created_at, consumed) "
                  "VALUES (?, 'h', 'suggest', '', '', ?, ?, ?)", (item, '[{"label": "x"}]', at, consumed))


def test_usable_options():
    assert not ag._has_usable_options('U1')                       # 从没出过
    _gen_opts('U1', '2026-12-10 17:00')
    assert ag._has_usable_options('U1')
    _consume_latest('U1')
    assert not ag._has_usable_options('U1')                       # 用过的不算
    _gen_opts('U2', '2026-12-10 17:00')
    with ag._runs_conn() as c:
        c.execute("INSERT INTO runs(item_id, instruction, status, finished_at) VALUES ('U2', 'x', 'done', '2026-12-10 17:30')")
    assert not ag._has_usable_options('U2')                       # 早于最近一次执行结束
    with ag._conn() as c:
        c.execute("INSERT INTO generations(item_id, basis_hash, kind, options_json, created_at) "
                  "VALUES ('U3', 'h', 'interpret', '[{\"label\": \"x\"}]', '2026-12-10 17:00')")
    assert ag._has_usable_options('U3')                           # 我写的决定在等确认


def _pregen(items, **kw):
    core = mock.Mock()
    core.load.return_value = {'items': items}
    core.now.return_value = datetime(2026, 12, 10, 17, 40)
    core.reply_target.return_value = None
    with mock.patch.object(ag, 'suggest', return_value=({'options': [{'label': 'x', 'actions': []}]}, None)) as sg, \
            mock.patch.object(ag, 'cache_put'), mock.patch.object(ag, 'apply_digest'), \
            mock.patch.object(ag, 'others_text', return_value=('', None)), \
            mock.patch.object(ag, 'buckets', return_value={i['id']: 'todo' for i in items}):
        ag.pregenerate(core, **kw)
    return [c.args[0]['id'] for c in sg.call_args_list]


def _it(i):
    return {'id': i, 'title': 't', 'status': 'todo', 'priority': 'P1', 'history': [], 'unread': False, 'next': 'x'}


def test_stale_options_regenerated_inside_the_gap():
    # 选项 17:20 出、执行 17:30 结束，17:40 还在 60 分钟间隔内也要重出
    _gen_opts('P1', '2026-12-10 17:20')
    with ag._runs_conn() as c:
        c.execute("INSERT INTO runs(item_id, instruction, status, finished_at) VALUES ('P1', 'x', 'done', '2026-12-10 17:30')")
    assert _pregen([_it('P1')]) == ['P1']


def test_only_missing_leaves_items_that_have_options():
    with ag._conn() as c:
        c.execute("INSERT INTO generations(item_id, basis_hash, kind, options_json, created_at) "
                  "VALUES ('P2', 'other-basis', 'suggest', '[{\"label\": \"x\"}]', '2026-12-10 15:00')")
    assert _pregen([_it('P2'), _it('P3')], only_missing=True) == ['P3']
    assert _pregen([_it('P3')], only_missing=True, exclude={'P3'}) == []


def test_lark_fill_backs_off_after_a_failure():
    from dbox.engine import larkd
    a = mock.Mock()
    a.pregenerate.return_value = (0, 1, ['D9: boom'])
    failed = {}
    larkd.fill_missing_options(mock.Mock(), a, failed, now=1000)
    assert failed == {'D9': 1000}
    a.pregenerate.return_value = (0, 0, [])
    larkd.fill_missing_options(mock.Mock(), a, failed, now=1100)
    assert a.pregenerate.call_args.kwargs['exclude'] == {'D9'}
    larkd.fill_missing_options(mock.Mock(), a, failed, now=1000 + larkd.OPTIONS_RETRY_S + 1)
    assert a.pregenerate.call_args.kwargs['exclude'] == set()


# ---- 12-11：引擎 buckets() 和界面同一口径——出选项中的事项是 preparing，不推不列，但预生成照样补 ----

def test_engine_buckets_hide_items_without_options():
    now = datetime(2026, 12, 11, 10, 0)
    fresh = dict(_it('B1'), changed_at='2026-12-11 09:55')
    old = dict(_it('B2'), changed_at='2026-12-11 09:45')            # 超过 10 分钟 → 兜底回「轮到我」
    confirm = dict(_it('B3'), changed_at='2026-12-11 09:55', pending_confirm=True)
    has = dict(_it('B4'), changed_at='2026-12-11 09:55')
    _gen_opts('B4', '2026-12-11 09:56')
    waiting = dict(_it('B5'), status='waiting', changed_at='2026-12-11 09:55')
    bk = ag.buckets([fresh, old, confirm, has, waiting], now)
    assert bk == {'B1': 'preparing', 'B2': 'todo', 'B3': 'todo', 'B4': 'todo', 'B5': 'waiting'}


def test_engine_buckets_count_from_the_latest_run_end():
    _gen_opts('B6', '2026-12-11 09:00')
    with ag._runs_conn() as c:
        c.execute("INSERT INTO runs(item_id, instruction, status, finished_at) VALUES ('B6', 'x', 'done', '2026-12-11 09:58')")
    it = dict(_it('B6'), changed_at='2026-12-11 08:00')
    assert ag.buckets([it], datetime(2026, 12, 11, 10, 0)) == {'B6': 'preparing'}
    assert ag.buckets([it], datetime(2026, 12, 11, 10, 8)) == {'B6': 'todo'}


def test_pregenerate_fills_hidden_items():
    core = mock.Mock()
    core.load.return_value = {'items': [_it('B7'), _it('B8')]}
    core.now.return_value = datetime(2026, 12, 10, 17, 40)
    core.reply_target.return_value = None
    with mock.patch.object(ag, 'suggest', return_value=({'options': [{'label': 'x', 'actions': []}]}, None)) as sg, \
            mock.patch.object(ag, 'cache_put'), mock.patch.object(ag, 'apply_digest'), \
            mock.patch.object(ag, 'others_text', return_value=('', None)), \
            mock.patch.object(ag, 'buckets', return_value={'B7': 'preparing', 'B8': 'waiting'}):
        ag.pregenerate(core, only_missing=True)
    assert [c.args[0]['id'] for c in sg.call_args_list] == ['B7']

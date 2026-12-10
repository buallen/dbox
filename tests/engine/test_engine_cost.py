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

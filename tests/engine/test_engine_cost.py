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

"""A waiting item returns to My turn when the PR it waits on is merged or closed (ported from test_dbox_waiting_nudge)."""
from __future__ import annotations

import json
from datetime import timedelta
from unittest import mock

from dbox.engine import core


def ago(days):
    return (core.now() - timedelta(days=days)).strftime('%Y-%m-%d %H:%M')


def snap(state, review=False):
    pr = {'state': state, 'isDraft': False, 'headRefOid': 'abcdef123', 'reviewDecision': 'APPROVED',
          'reviews': [], 'mergedAt': None, 'title': 'x'}
    with mock.patch.object(core, 'run', return_value=(json.dumps(pr), None)):
        s, err = core.check_gh_pr({'type': 'gh_pr', 'repo': 'o/r', 'number': 1, 'review': review})
    assert err is None
    return s


def test_merged_or_closed_is_my_turn():
    assert snap('MERGED')['ball_in_my_court']
    assert snap('CLOSED')['ball_in_my_court']


def test_open_pr_not_reviewing_is_not_my_turn():
    assert not snap('OPEN')['ball_in_my_court']


def test_waiting_item_rotates_when_pr_merges():
    it = {'id': 'D1', 'title': 't', 'status': 'waiting', 'next': '等甲回复', 'created': ago(30),
          'history': [{'at': ago(1), 'by': 'kan', 'note': '轮到我 → 等对方'}],
          'watch_state': {'gh_pr:o/r#1': {'fp': 'OPEN|abcdef12|APPROVED|0'}}}
    core._apply_snap(it, 'gh_pr:o/r#1', {'type': 'gh_pr', 'repo': 'o/r', 'number': 1}, snap('MERGED'), [])
    assert it['status'] == 'todo'

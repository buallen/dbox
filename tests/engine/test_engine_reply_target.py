"""Reply target choice, withdrawn messages, lark-cli error text (ported from test_dbox_reply_target)."""
from __future__ import annotations

import json
import subprocess
from unittest import mock

from dbox.engine import conf, core


def state(ball, msgs):
    return {'kind': 'lark', 'ball_in_my_court': ball, 'label': 'x', 'recent': msgs}


def test_prefers_thread_waiting_on_me():
    it = {'watch_state': {
        'lark_thread:omt_a': state(False, [{'id': 'om_a1', 'time': '2026-12-03 11:07', 'kan': False, 'who': 'E', 'text': ''},
                                           {'id': 'om_a2', 'time': '2026-12-03 11:12', 'kan': True, 'who': 'Ada', 'text': ''}]),
        'lark_thread:omt_b': state(True, [{'id': 'om_b1', 'time': '2026-12-03 14:02', 'kan': False, 'who': 'I', 'text': ''}]),
    }}
    assert core.reply_target(it)['mid'] == 'om_b1'


def test_single_thread_unchanged():
    it = {'watch_state': {'lark_thread:omt_a': state(False, [{'id': 'om_a2', 'time': 't', 'kan': True, 'who': 'Ada', 'text': ''}])}}
    assert core.reply_target(it)['mid'] == 'om_a2'


def test_chat_target_skips_my_own_messages_flagged_mine():
    it = {'watch_state': {'lark_chat:oc_a': state(True, [{'id': 'om_1', 'time': '1', 'who': 'Bob', 'text': 'q?'},
                                                         {'id': 'om_2', 'time': '2', 'who': '我', 'mine': True, 'text': 'a'}])}}
    assert core.reply_target(it)['mid'] == 'om_1'


def test_withdrawn_message_dropped():
    raw = [{'message_id': 'om_1', 'create_time': '2026-12-03 14:02', 'sender': {'id': 'ou_x', 'sender_type': 'user', 'name': 'I'},
            'content': 'q?'},
           {'message_id': 'om_2', 'create_time': '2026-12-03 14:16', 'sender': {'id': conf.S.me_cli_id, 'sender_type': 'user'},
            'content': '[Invalid rich text JSON]', 'deleted': True}]
    with mock.patch.object(core, 'lark_json', return_value=(raw, None)):
        msgs, err = core.check_lark_thread({'thread': 'omt_a'})
    assert [m['id'] for m in msgs] == ['om_1']
    assert core.lark_snapshot(msgs, {})['ball_in_my_court']


def test_extracts_api_error_before_notice():
    body = {'ok': False, 'error': {'code': 230011, 'message': 'The message was withdrawn.'},
            '_notice': {'update': {'message': 'x' * 400}}}
    done = subprocess.CompletedProcess([], 1, stdout='', stderr=json.dumps(body))
    with mock.patch.object(core.subprocess, 'run', return_value=done):
        out, err = core.run(['lark-cli'])
    assert out is None and err == '230011 The message was withdrawn.'

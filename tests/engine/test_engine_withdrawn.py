"""The message to reply to was withdrawn (230011): reply to the newest live message in the same thread,
or don't send and say why (ported from test_dbox_withdrawn)."""
from __future__ import annotations

import json
from unittest import mock

from dbox.engine import core


def fake_run(thread_msgs, second_ok=True):
    calls = []

    def run(args, timeout=60):
        calls.append(args)
        if '+messages-reply' in args:
            mid = args[args.index('--message-id') + 1]
            if mid == 'om_gone':
                return '', 'error 230011 The message was withdrawn.'
            return (json.dumps({'ok': True, 'data': {'message_id': 'om_new'}}), '') if second_ok else ('', 'boom')
        if '+messages-mget' in args:
            return json.dumps({'data': {'messages': [{'thread_id': 'omt_1', 'chat_id': 'oc_1'}]}}), ''
        if '+threads-messages-list' in args:
            return json.dumps({'data': {'messages': thread_msgs}}), ''
        return '{}', ''
    return run, calls


def send(run, thread=True):
    with mock.patch.object(core, 'run', run), mock.patch.object(core, 'chat_meta', return_value={'chat': 'oc_1'}), \
            mock.patch.object(core, 'chat_members', return_value={}):
        return core.send_reply_any({'mid': 'om_gone', 'thread': thread}, '你好')


def test_falls_back_to_newest_live_message_in_same_thread():
    run, calls = fake_run([{'message_id': 'om_dead', 'deleted': True}, {'message_id': 'om_live'},
                           {'message_id': 'om_gone', 'deleted': True}])
    assert send(run) == (True, 'om_new', 'api')
    retry = [c for c in calls if '+messages-reply' in c][-1]
    assert retry[retry.index('--message-id') + 1] == 'om_live'
    assert '--reply-in-thread' in retry                 # still only inside the thread


def test_whole_thread_gone_does_not_send():
    run, calls = fake_run([{'message_id': 'om_a', 'deleted': True}, {'message_id': 'om_gone', 'deleted': True}])
    ok, info, _ = send(run)
    assert not ok and '整个撤回' in info
    assert len([c for c in calls if '+messages-reply' in c]) == 1


def test_non_thread_withdrawn_does_not_resend():
    run, _ = fake_run([{'message_id': 'om_live'}])
    ok, info, _ = send(run, thread=False)
    assert not ok and '已被撤回' in info


def test_api_failure_without_web_plugin_returns_the_reason_not_an_exception():
    """Edge case 2: no `[send] web_plugin` -> an API failure comes back as (False, reason, "api")."""
    for err in ('error 230027 user_unauthorized external-chat', 'boom'):
        def run(args, timeout=60, err=err):
            return ('', err) if '+messages-reply' in args else ('{}', '')
        with mock.patch.object(core, 'run', run), mock.patch.object(core, 'chat_meta', return_value={'chat': 'oc_1'}), \
                mock.patch.object(core, 'chat_members', return_value={}):
            ok, info, via = core.send_reply_any({'mid': 'om_x', 'thread': False}, '同一句 ' + err)
        assert (ok, via) == (False, 'api') and info == err


def test_attachment_without_web_plugin_says_what_is_missing():
    with mock.patch.object(core, 'chat_meta', return_value={'chat': 'oc_1', 'name': '群'}), \
            mock.patch.object(core, 'chat_members', return_value={}):
        ok, info, via = core.send_reply_any({'mid': 'om_x'}, 'hi', ['/tmp/a.csv'])
    assert (ok, via) == (False, 'web') and 'web_plugin' in info

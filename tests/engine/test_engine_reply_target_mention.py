"""A reply that @-mentions someone goes to the conversation where that person
spoke (ported from test_dbox_reply_target_mention).

The default choice can land in a group that only carries bot notifications,
where the person being @-mentioned is not a member and the send is refused.
"""
from __future__ import annotations

from unittest import mock

from dbox.engine import core

ITEM = {'id': 'D1', 'watch_state': {
    'lark_chat:oc_dev': {'kind': 'lark', 'label': 'Developers', 'ball_in_my_court': True, 'recent': [
        {'id': 'om_bot', 'time': '2026-12-09 16:00', 'who': 'notification Bot', 'kan': False, 'text': 'New ticket'}]},
    'lark_thread:omt_t': {'kind': 'lark', 'label': 'Tickets', 'recent': [
        {'id': 'om_b', 'time': '2026-12-09 11:36', 'who': 'Bob Lee', 'kan': False, 'text': 'sent to vendor'},
        {'id': 'om_me', 'time': '2026-12-09 15:27', 'who': 'Ada Wu', 'kan': True, 'text': 'thanks'}]}}}


def test_mention_picks_the_conversation_where_that_person_spoke():
    assert core.reply_target(ITEM)['mid'] == 'om_bot'          # the default lands in the bot group
    t = core.reply_target_for(ITEM, '@Bob Lee Thanks. One more point')
    assert (t['mid'], t['thread']) == ('om_me', True)          # thread: reply to its latest message


def test_no_mention_keeps_default_choice():
    with mock.patch.object(core, 'reply_target', return_value={'mid': 'default'}):
        assert core.reply_target_for(ITEM, '没有点名')['mid'] == 'default'


def test_mention_of_someone_not_in_any_watch_keeps_default():
    with mock.patch.object(core, 'reply_target', return_value={'mid': 'default'}):
        assert core.reply_target_for(ITEM, '@Carol Tan hi')['mid'] == 'default'


def test_mention_in_a_chat_quotes_that_persons_last_message():
    it = {'watch_state': {
        'lark_chat:oc_a': {'kind': 'lark', 'label': 'A', 'ball_in_my_court': True, 'recent': [
            {'id': 'om_1', 'time': '2026-12-09T10:00:00', 'who': 'Carol Tan', 'text': 'ping'}]},
        'lark_chat:oc_b': {'kind': 'lark', 'label': 'B', 'recent': [
            {'id': 'om_2', 'time': '2026-12-09T09:00:00', 'who': 'Bob Lee', 'text': 'question?'},
            {'id': 'om_3', 'time': '2026-12-09T09:30:00', 'who': 'Ada Wu', 'mine': True, 'text': 'on it'}]}}}
    t = core.reply_target_for(it, '@Bob Lee done')
    assert t == {'mid': 'om_2', 'thread': False, 'label': 'B', 'quote': 'Bob Lee：question?'}

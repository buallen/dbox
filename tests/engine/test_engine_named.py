"""Messages that address me by name are never triaged as "none" (ported from test_dbox_named_kan)."""
from __future__ import annotations

import sqlite3

import pytest

from dbox.engine import agent, conf, core

PEER = {'id': 'ou_peer', 'name': '同事甲', 'sender_type': 'user'}


def lark(content, sender=PEER, mentions=None, mid='om_1'):
    return {'message_id': mid, 'create_time': '2026-12-02 09:01', 'sender': sender,
            'content': content, 'mentions': mentions or []}


def test_at_mention_in_mentions_list():
    assert core.names_kan(lark('这个有空看下吗？', mentions=[{'id': conf.S.me_cli_id}]))


def test_at_tag_in_raw_content():
    raw = f'<at user_id="{conf.S.me_cli_id}">Ada Wu</at> 更正一下第 2 条：测试环境的表能建'
    assert core.names_kan(lark(raw))
    assert core.msg_brief(lark(raw))['named']


@pytest.mark.parametrize('text', ['Ada，今天凌晨那场攻击跟你同步一下', 'Ada Wu 这个有空看下吗？', 'Hi Ada, thanks for checking',
                                  'ada: 帮忙看下', 'Ada 哥，这个你定一下', 'ada哥 我的也是 review bot', 'Ada 在吗',
                                  '@Ada Wu 麻烦 approve', 'Wu Ada，请看'])
def test_direct_address_at_start(text):
    assert core.names_kan(lark(text))


@pytest.mark.parametrize('m', [
    lark('assigned to Ada Wu, FYI'),                                   # mentioned in passing: the model decides
    lark('Adamsville 的那家店今天上线了'),                              # not a name
    lark('大家看下这个 PR'),
    lark('Ada 的 PR 已经合了'),                                        # third person
    lark("Ada's script is down"),
    lark('Ada Wu is on leave today'),
    lark('Ada，你看下', sender={'id': 'ou_me_cli', 'name': 'Ada Wu', 'sender_type': 'user'}),   # me myself
    lark('<at user_id="ou_me_cli">Ada Wu</at> changed record',
         sender={'id': 'cli_x', 'name': 'Tasks', 'sender_type': 'app'}),                        # bot card
    lark('Bob Lee invited Ada Wu to the chat.', sender={}),            # system message
    lark('<at user_id="ou_other">Bob</at> 看下'),
])
def test_not_named(m):
    assert not core.names_kan(m)
    assert not core.msg_brief(m)['named']


def brief(mid, text, named=False, kan=False, who='Bob Lee', t='2026-12-02 09:01'):
    return {'id': mid, 'time': t, 'who': 'Ada Wu' if kan else who, 'kan': kan, 'named': named, 'text': text}


@pytest.fixture
def fake_model(monkeypatch):
    prompts = []

    def install(routes, new_items=()):
        def _call(prompt, **kw):
            prompts.append((prompt, kw.get('system')))
            return {'routes': routes, 'new_items': list(new_items)}, None
        monkeypatch.setattr(agent, 'call_claude', _call)
        return prompts
    return install


def test_rule_4a_in_system_prompt_and_marker_in_lines(fake_model):
    assert '4a.' in agent.ROUTE_SYSTEM and '【点名 {ME}】' in agent.ROUTE_SYSTEM
    prompts = fake_model([{'message_id': 'm1', 'item_id': 'none'}, {'message_id': 'm2', 'item_id': 'none'}])
    msgs = {'m1': brief('m1', '更正一下第 2 条', named=True), 'm2': brief('m2', '大家早', who='Carol Tan')}
    agent._route_one('Data Team', [], msgs, {})
    prompt, system = prompts[0]
    assert 'Bob Lee【点名 Ada Wu】：更正一下第 2 条' in conf.S.P(prompt)
    assert 'Carol Tan【点名' not in prompt
    assert system is agent.ROUTE_SYSTEM


def test_named_none_becomes_new_item_others_untouched(fake_model):
    fake_model([{'message_id': 'm1', 'item_id': 'none'}, {'message_id': 'm2', 'item_id': 'none'},
                {'message_id': 'm3', 'item_id': 'D07'}])
    items = [{'id': 'D07', 'title': '旧事', 'context': '', 'next': ''}]
    msgs = {'m1': brief('m1', '测试环境要不要建 product_dim_monthly？', named=True),
            'm2': brief('m2', '收到', who='Carol Tan'),
            'm3': brief('m3', 'Ada，D07 那个呢', named=True)}
    out, new_items, err, _ = agent._route_one('Data Team', items, msgs, {})
    assert err is None
    assert out == {'m1': 'new:named-kan', 'm2': 'none', 'm3': 'D07'}
    assert len(new_items) == 1
    n = new_items[0]
    assert (n['key'], n['kind'], n['status'], n['priority']) == ('named-kan', '跟进', 'todo', 'P2')
    assert 'product_dim_monthly' in n['context'] and len(n['title']) <= 40


def test_model_omitting_named_message_is_also_guarded(fake_model):
    fake_model([])                         # the model skips it -> setdefault none -> still guarded
    out, new_items, _, _ = agent._route_one('Data Team', [], {'m1': brief('m1', 'Ada Wu 这个有空看下吗？', named=True)}, {})
    assert out['m1'] == 'new:named-kan' and len(new_items) == 1


def test_key_collision_with_model_new_item(fake_model):
    fake_model([{'message_id': 'm1', 'item_id': 'new:named-kan'}, {'message_id': 'm2', 'item_id': 'none'}],
               [{'key': 'named-kan', 'title': '模型自己建的', 'kind': '回复', 'status': 'todo',
                 'priority': 'P1', 'context': 'x', 'next': 'y'}])
    msgs = {'m1': brief('m1', '请 Ada 回复', named=True), 'm2': brief('m2', 'Ada，另一件事', named=True)}
    out, new_items, _, _ = agent._route_one('群', [], msgs, {})
    assert out == {'m1': 'new:named-kan', 'm2': 'new:named-kan-x'}
    assert sorted(n['key'] for n in new_items) == ['named-kan', 'named-kan-x']


def test_already_routed_messages_not_reguarded(fake_model):
    fake_model([])
    out, new_items, _, todo = agent._route_one('群', [], {'m1': brief('m1', 'Ada，旧消息', named=True)}, {'m1': 'none'})
    assert todo == [] and new_items == []


class FakeCore:
    @staticmethod
    def ts():
        return '2026-12-02 17:00'

    @staticmethod
    def wkey(w):
        return w.get('thread') or w.get('chat') or ''


def test_named_message_creates_item_and_route(monkeypatch):
    """Full triage_new: the guard's item is created, watches the thread, and routes record its id."""
    monkeypatch.setattr(agent, 'call_claude', lambda prompt, **kw: (
        {'routes': [{'message_id': 'om_named', 'item_id': 'none'}, {'message_id': 'om_chat', 'item_id': 'none'}],
         'new_items': []}, None))
    db = {'items': [{'id': 'D30', 'title': 'x', 'status': 'waiting', 'created': '2026-12-02 16:15'}]}
    g = {'kind': 'lark', 'chat': 'oc_data', 'thread': 'omt_t1', 'guid': '', 'label': 'Data Team', 'link': '',
         'msgs': {'om_named': brief('om_named', 'Ada Wu 更正：测试环境的 product_dim_monthly 能建，你觉得要建就说', named=True),
                  'om_chat': brief('om_chat', '好的', who='Carol Tan')}}
    notes = agent.triage_new(FakeCore, db, [g], workers=1)
    new = [i for i in db['items'] if i['id'] == 'D31']
    assert len(new) == 1, notes
    assert new[0]['status'] == 'todo' and new[0]['who'] == 'Bob Lee'
    assert new[0]['watch'][0] == {'type': 'lark_thread', 'thread': 'omt_t1', 'label': 'Data Team'}
    with sqlite3.connect(conf.S.agent_db) as c:
        rows = dict(c.execute('SELECT message_id, item_id FROM routes'))
    assert rows == {'om_named': 'D31', 'om_chat': 'none'}


def test_triage_new_on_an_empty_box_numbers_from_d01(monkeypatch):
    """A fresh install has no items: the first discovered item is D01 (max() of nothing used to crash
    after the routes were already committed, losing those messages for good)."""
    monkeypatch.setattr(agent, 'call_claude', lambda prompt, **kw: (
        {'routes': [{'message_id': 'om_1', 'item_id': 'new:a'}],
         'new_items': [{'key': 'a', 'title': '回复 Bob 的问题', 'kind': '回复', 'status': 'todo', 'priority': 'P1',
                        'context': 'c', 'next': 'n'}]}, None))
    db = {'items': []}
    g = {'kind': 'lark', 'chat': 'oc_dm', 'thread': '', 'guid': '', 'label': 'Bob Lee 私聊', 'link': '',
         'msgs': {'om_1': brief('om_1', '在吗，问个事')}}
    notes = agent.triage_new(FakeCore, db, [g], workers=1)
    assert [i['id'] for i in db['items']] == ['D01'], notes
    with sqlite3.connect(conf.S.agent_db) as c:
        assert dict(c.execute('SELECT message_id, item_id FROM routes')) == {'om_1': 'D01'}


def test_route_chats_numbering_ignores_ids_that_are_not_dn(monkeypatch):
    monkeypatch.setattr(agent, 'call_claude', lambda prompt, **kw: (
        {'routes': [{'message_id': 'om_1', 'item_id': 'new:a'}],
         'new_items': [{'key': 'a', 'title': '处理新问题', 'kind': '回复', 'status': 'todo', 'priority': 'P1',
                        'context': 'c', 'next': 'n'}]}, None))
    it = {'id': 'D07', 'title': 'x', 'status': 'todo', 'created': '2026-12-02 16:00', 'watch': []}
    db = {'items': [it, {'id': 'imported-1', 'title': 'y', 'status': 'done', 'created': '2026-12-01 10:00'}]}
    cj = {'msgs': {'om_1': brief('om_1', '新问题')}, 'refs': [(it, 'lark_chat:oc_1', {'type': 'lark_chat', 'chat': 'oc_1'})],
          'label': 'Group'}
    routes, notes = agent.route_chats(FakeCore, db, {'oc_1': cj}, workers=1)
    assert [i['id'] for i in db['items']][-1] == 'D08', notes


def test_my_own_name_comes_from_config_not_a_hardcoded_one(engine):
    # Ada Wu 的配置下，「等 Ada」是等我自己（仍轮到我），「等 kan」是在等别人
    assert not agent.waiting_on_other("等 Ada 自己看完再定")
    assert agent.waiting_on_other("等 kan 回复上线时间")
    words = agent._tokens("ask kan and ada about the deploy")
    assert "kan" in words and "ada" not in words

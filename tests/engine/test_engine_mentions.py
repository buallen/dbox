"""「@全名」becomes a real mention; unknown @names block the send (ported from test_dbox_mentions).

The legacy test also covered the private web sender's own mention splitter;
that plugin is not part of this repository (`[send] web_plugin`)."""
from __future__ import annotations

import json

from dbox.engine import conf, core

MEM = {'Bob Lee': 'ou_b', 'Carol Tan': 'ou_c', 'Ada Wu': 'ou_a', 'Ada': 'ou_short'}
T = ("Thanks @Bob Lee, good catch, re-tagging here.\n@Carol Tan could you confirm two things:\n"
     "- The 10 Malaysia merchants?\n- **shop-one**: hold or move?\nBob, I'll let you know.")


def test_find_mentions():
    found, unknown = core.find_mentions(T, MEM)
    assert found == [('Bob Lee', 'ou_b'), ('Carol Tan', 'ou_c')] and unknown == []
    assert core.find_mentions('@Ada Wu hi', MEM)[0] == [('Ada Wu', 'ou_a')]                 # longest name first
    assert core.find_mentions('mail ada.wu@example.com', MEM) == ([], [])                  # an email is no mention
    assert core.find_mentions('hi @Nobody Here', MEM)[1] == ['@Nobody Here']               # not in chat -> blocked
    assert core.find_mentions('no mention', {}) == ([], [])
    assert core.find_mentions('@QA ABC-7440 进展：', MEM)[1] == ['@QA']                     # a ticket key is not a name
    assert core.find_mentions("@Dan's Assistant 转给 @Ada Wu", {**MEM, "Dan's Assistant": 'ou_d'})[1] == []


def test_post_with_mentions_layout():
    paras = json.loads(core.post_with_mentions(T, MEM))['zh_cn']['content']
    assert paras[0] == [{'tag': 'text', 'text': 'Thanks ', 'style': []}, {'tag': 'at', 'user_id': 'ou_b'},
                        {'tag': 'text', 'text': ', good catch, re-tagging here.', 'style': []}]
    assert paras[1][0] == {'tag': 'at', 'user_id': 'ou_c'}
    assert paras[2] == [{'tag': 'md', 'text': "- The 10 Malaysia merchants?\n- **shop-one**: hold or move?"}]
    assert paras[3] == [{'tag': 'md', 'text': "Bob, I'll let you know."}]           # plain line after a list: own paragraph
    assert not any('<at' in json.dumps(p) for p in paras)                             # previews never show <at ...>
    bold = json.loads(core.post_with_mentions('@Ada Wu **x** y', MEM))['zh_cn']['content'][0]
    assert {'tag': 'text', 'text': 'x', 'style': ['bold']} in bold


def test_private_chat_with_attachment_finds_the_chat_by_the_other_name(monkeypatch):
    """A p2p chat has no name; the web channel finds it by the other person's name."""
    monkeypatch.setenv('DBOX_DRYRUN_SEND', '1')
    monkeypatch.setattr(core, 'chat_meta', lambda mid: {'chat': 'oc_p', 'name': '', 'external': False, 'p2p': True})
    monkeypatch.setattr(core, 'chat_members', lambda chat: {'Ada Wu': conf.S.me_cli_id, 'Bob Lee': 'ou_b'})
    ok, info, via = core.send_reply_any({'mid': 'om_p'}, 'hi', ['/tmp/a.csv'])
    assert ok and via == 'web' and '"chat": "Bob Lee"' in info
    monkeypatch.setattr(core, 'chat_members', lambda chat: {'Ada Wu': conf.S.me_cli_id})
    assert core.send_reply_any({'mid': 'om_p2'}, 'hi', ['/tmp/a.csv'])[0] is False


def test_member_lookup_failure_is_reported_not_blamed_on_the_name(monkeypatch):
    """lark-cli without +chat-members-list (old version first on PATH) used to look like
    「@Bob Lee is not in this chat」; the real reason must be shown instead."""
    monkeypatch.setattr(core, 'chat_meta', lambda mid: {'chat': 'oc_f', 'name': 'g', 'external': False, 'p2p': False})
    monkeypatch.setattr(core, 'run', lambda args, timeout=60: (None, 'unknown subcommand "+chat-members-list"'))
    assert core.chat_members('oc_f') == {}
    ok, info, _ = core._send_reply_any({'mid': 'om_f'}, '@Bob Lee hi')
    assert not ok and '取不到这个会话的成员' in info and 'unknown subcommand' in info
    monkeypatch.setattr(core, 'run', lambda args, timeout=60: (json.dumps({'data': {'users': []}}), None))
    assert core.chat_members('oc_f') == {} and 'oc_f' not in core._MEMBERS_ERR   # a real empty list clears the error
    ok, info, _ = core._send_reply_any({'mid': 'om_f'}, '@Bob Lee hi')
    assert not ok and '不是这个会话里的人' in info

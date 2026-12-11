"""Hosted mode: b only tidies up; B picks an option for me and runs it (ported from test_dbox_hosted_full).

B's reply actions also pass the autonomy policy (config `policy`, `[contacts] whitelist`):
the legacy engine had no such gate, so its tests run here under `policy = "aggressive"`,
and the gate itself is checked separately under the default `balanced`."""
from __future__ import annotations

from datetime import timedelta
from unittest import mock

import pytest

from dbox.engine import agent as AG
from dbox.engine import conf
from dbox.engine import core as CORE
from dbox.engine import larkd as LARK
from dbox.engine import verbs as ENGINE


def ago(minutes):
    return (CORE.now() - timedelta(minutes=minutes)).strftime('%Y-%m-%d %H:%M')


def item(last_by_me=False, **kw):
    msgs = [{'time': ago(30), 'who': '甲', 'kan': False, 'text': '能 24 号上线吗？'}]
    if last_by_me:
        msgs.append({'time': ago(10), 'who': 'Ada Wu', 'kan': True, 'text': '可以'})
    it = {'id': 'D1', 'title': '回甲上线时间', 'status': 'todo', 'priority': 'P1', 'next': '回甲', 'who': '甲',
          'created': ago(600), 'history': [],
          'watch_state': {'lark:omt_1': {'kind': 'lark', 'label': '话题', 'recent': msgs}}}
    it.update(kw)
    return it


REPLY = {'label': '回甲：24 号可以', 'actions': [{'type': 'reply', 'text': '24 号可以'}, {'type': 'status', 'to': 'waiting'}]}
TGT = {'mid': 'om_1', 'label': '话题'}
NO_REVIEW = {'web_plugin': '', 'review': False, 'no_new_topics': []}   # these cases are about the policy, not send review


@pytest.fixture
def aggressive(reconfigure):
    reconfigure(policy='aggressive', send=NO_REVIEW)


def guard(it, o, external=False):
    with mock.patch.object(CORE, 'reply_target', return_value=TGT):
        return CORE.full_guard(it, o, lambda t: external)


def test_plain_reply_to_a_question_passes(aggressive):
    assert guard(item(), REPLY) is None


def test_i_spoke_last_means_reply_would_chase(aggressive):
    assert '催人' in guard(item(last_by_me=True), REPLY)


def test_i_spoke_last_flagged_mine_also_counts(aggressive):
    it = item()
    it['watch_state']['lark:omt_1']['recent'].append({'time': ago(5), 'who': '我', 'mine': True, 'text': '可以'})
    assert '催人' in guard(it, REPLY)


def test_external_cross_item_files_and_p0_are_held(aggressive):
    assert '外部群' in guard(item(), REPLY, external=True)
    assert 'D9' in guard(item(), {'label': 'x', 'actions': [{'type': 'reply', 'text': 'a', 'item': 'D9'}]})
    assert '附件' in guard(item(), {'label': 'x', 'actions': [{'type': 'reply', 'text': 'a', 'files': ['/f']}]})
    assert 'P0' in guard(item(), {'label': 'x', 'actions': [{'type': 'priority', 'to': 'P0'}]})


def test_non_reply_options_pass_even_if_i_spoke_last(aggressive):
    assert guard(item(last_by_me=True), {'label': '派 agent 修', 'actions': [{'type': 'run', 'text': '修 bug 提 PR'}]}) is None


def test_balanced_policy_holds_a_reply_to_someone_not_whitelisted(reconfigure):
    reconfigure(policy='balanced', send=NO_REVIEW)
    assert '自治策略' in guard(item(), REPLY)
    reconfigure(policy='balanced', contacts={'whitelist': ['甲']}, send=NO_REVIEW)
    assert guard(item(), REPLY) is None


@pytest.fixture
def full_round(aggressive):
    with CORE.locked():
        CORE.save({'items': [item()], 'next_id': 2})
    it = CORE.load()['items'][0]
    AG.cache_put('D1', AG.basis(it), {'summary': 's', 'situation': 's',
                                      'options': [REPLY, {'label': '暂缓', 'actions': [{'type': 'snooze', 'text': '1d'}]}]},
                 now_ts=CORE.ts())
    lk = mock.Mock()
    lk.execute.return_value = (True, '已执行：回甲')
    with mock.patch.object(CORE, 'load_lark', return_value=lk), \
            mock.patch.object(CORE, 'reply_target', return_value=TGT), \
            mock.patch.object(CORE, 'chat_meta', return_value={'external': False}), \
            mock.patch.object(AG, 'others_text', return_value=('', [])):
        yield lk


def test_act_runs_the_chosen_option_once(full_round):
    with mock.patch.object(AG, 'full_decide', return_value=({'decision': 'act', 'option': 1, 'why': '对方问日期'}, None)) as fd:
        done, n = CORE.autopilot_full(quiet=True)
        assert (len(done), n) == (1, 1)
        args = full_round.execute.call_args
        assert args.args[2] == 'D1' and args.args[3]['actions'] == REPLY['actions']
        assert args.kwargs['surface'] == '全权托管 B'
        CORE.autopilot_full(quiet=True)                   # the same situation is judged only once
        assert fd.call_count == 1
    head, lines, cnt = CORE.hosted_digest(ago(5))
    assert '替你拍板 1 件' in head
    assert any('回甲：24 号可以' in ln for ln in lines)


def test_hold_or_guard_never_executes(full_round):
    with mock.patch.object(AG, 'full_decide', return_value=({'decision': 'hold', 'option': 0, 'why': '要承诺日期'}, None)):
        CORE.autopilot_full(quiet=True)
    full_round.execute.assert_not_called()
    with AG._auto_conn() as c:
        c.execute('DELETE FROM auto_log')                 # judged once per situation; start a new scene
    with CORE.locked():
        CORE.save({'items': [item(last_by_me=True)], 'next_id': 2})
    it = CORE.load()['items'][0]
    AG.cache_put('D1', AG.basis(it), {'summary': 's', 'situation': 's', 'options': [REPLY]}, now_ts=CORE.ts())
    with mock.patch.object(AG, 'full_decide', return_value=({'decision': 'act', 'option': 1, 'why': 'x'}, None)):
        CORE.autopilot_full(quiet=True)
    full_round.execute.assert_not_called()
    _, lines, _ = CORE.hosted_digest(ago(5))
    assert any('催人' in ln for ln in lines)


def test_dry_run_changes_nothing(full_round):
    with mock.patch.object(AG, 'full_decide', return_value=({'decision': 'act', 'option': 1, 'why': 'x'}, None)):
        CORE.autopilot_full(dry=True, quiet=True)
    full_round.execute.assert_not_called()
    assert CORE.hosted_digest(ago(5))[2] == 0


def test_hosted_levels_on_switch_and_off():
    with CORE.locked():
        CORE.save({'items': [], 'next_id': 1})
    open(conf.S.bot_pause_file, 'w').write('paused\n')

    def call(p):
        with mock.patch.object(ENGINE, '_detach'):
            return ENGINE.hosted_mode(None, CORE, AG, p)
    assert call({})['level'] == ''
    r = call({'on': True, 'level': 'full'})
    assert (r['on'], r['level']) == (True, 'full') and CORE.hosted_level() == 'full'
    since = r['since']
    r = call({'on': True})                                # B -> b keeps the start time
    assert (r['level'], r['since']) == ('safe', since)
    assert '换到托管 b' in r['message']
    r = call({'on': False})
    assert (r['on'], CORE.hosted_level()) == (False, '')
    assert r['summary'][0].startswith('托管 b')


def test_hosted_report_and_command():
    core = mock.Mock()
    core.hosted_level.return_value = 'full'
    core.now.return_value = CORE.now()
    core.hosted_digest.return_value = ('替你拍板 1 件', ['  替你拍板  D1 回甲：24 号可以'], 1)
    text = LARK.hosted_report(core, 3)
    assert '全权托管 B' in text and '过去 3 小时' in text
    assert core.hosted_digest.call_args.args[0] == (CORE.now() - timedelta(hours=3)).strftime('%Y-%m-%d %H:%M')
    sent = []
    with mock.patch.object(LARK, 'reply_text', side_effect=lambda mid, t, *a: sent.append(t)), \
            mock.patch.object(LARK, 'item_of_thread', return_value=None):
        core.load.return_value = {'items': []}
        for cmd in ('托管', '托管 3h', '托管记录 2 天'):
            LARK.handle(core, AG, 'om_x', cmd)
    assert len(sent) == 3
    assert core.hosted_digest.call_args.args[0][:10] == (CORE.now() - timedelta(hours=48)).strftime('%Y-%m-%d')

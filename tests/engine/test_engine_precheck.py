"""Options that claim "I already did X on this Mac" are checked locally before an agent is started (12-11)."""
from __future__ import annotations

from unittest import mock

import pytest

from dbox.engine import agent, core, larkd


@pytest.fixture(autouse=True)
def _item():
    with core.locked():
        core.save({'items': [{'id': 'D1', 'title': 't', 'status': 'todo', 'priority': 'P1',
                              'history': [], 'created': core.ts()}], 'next_id': 2})
    with mock.patch.object(core, 'reply_target', return_value=None):
        yield


def _it():
    return core.load()['items'][0]


def _opt(path, **extra):
    return {'label': '我已存好，派 agent 实跑', 'precheck': {'paths': [str(path)], 'hint': '运行 store.sh'},
            'actions': [{'type': 'run', 'text': '实跑'}, {'type': 'status', 'to': 'waiting'}], **extra}


def test_validate_keeps_only_checkable_parts():
    res = {'options': [
        {'label': 'a', 'actions': [{'type': 'note', 'text': 'x'}], 'auto_continue': True,
         'precheck': {'keychain': ['claude-NEW_RELIC_QUERY_KEY', 'bad name; rm -rf', 'D1_URL'],
                      'paths': ['relative/file', '/tmp/x.sh'], 'hint': '运行 store.sh'}},
        {'label': 'b', 'actions': [{'type': 'note', 'text': 'x'}], 'auto_continue': True,
         'precheck': {'keychain': ['$(whoami)'], 'paths': ['nope']}},
    ]}
    a, b = agent.validate(res, False, core.parse_until)['options']
    assert a['precheck'] == {'keychain': ['NEW_RELIC_QUERY_KEY', 'D1_URL'], 'paths': ['/tmp/x.sh'], 'hint': '运行 store.sh'}
    assert a['auto_continue'] is True
    assert 'precheck' not in b and 'auto_continue' not in b     # nothing checkable left → a plain option


def test_keychain_check_reads_presence_only():
    calls = []

    def fake(argv, **kw):
        calls.append(argv)
        return mock.Mock(returncode=0 if argv[-1] == 'claude-HAVE' else 44)

    with mock.patch.object(agent.subprocess, 'run', side_effect=fake):
        assert agent.precheck_missing({'keychain': ['HAVE', 'MISSING']}) == ['钥匙串里没有 claude-MISSING']
    assert all('-w' not in argv for argv in calls)                # the secret value is never read


def test_unmet_precheck_starts_nothing_then_parks_on_the_second_try(tmp_path):
    f = tmp_path / 'secret.flag'
    with mock.patch.object(larkd, '_execute') as ex:
        ok, msg = larkd.execute(core, agent, 'D1', _opt(f), surface='终端')
        assert not ok and '前提还没满足' in msg and '运行 store.sh' in msg
        assert _it()['status'] == 'todo' and 'auto_continue' not in _it()
        ok, msg = larkd.execute(core, agent, 'D1', _opt(f), surface='终端')
    ex.assert_not_called()
    assert ok and '自动继续' in msg
    it = _it()
    assert it['status'] == 'waiting' and it['auto_continue']['actions'][0]['text'] == '实跑'
    assert it['next'].startswith('补好后自动继续') and 'precheck_miss' not in it


def test_auto_continue_option_parks_at_once_and_uses_up_the_options(tmp_path):
    o = _opt(tmp_path / 'secret.flag', auto_continue=True)
    agent.cache_put('D1', agent.basis(_it()), {'summary': 's', 'situation': 's', 'options': [o]}, now_ts=core.ts())
    with mock.patch.object(larkd, '_execute') as ex:
        ok, _ = larkd.execute(core, agent, 'D1', o)
    ex.assert_not_called()
    assert ok and _it()['status'] == 'waiting' and _it()['auto_continue']
    with agent._conn() as c:
        assert c.execute("SELECT consumed FROM generations WHERE item_id='D1'").fetchone()[0] == 1


def test_met_precheck_runs_the_option(tmp_path):
    f = tmp_path / 'secret.flag'
    f.write_text('ok')
    with mock.patch.object(larkd, '_execute', return_value=(True, '已执行')) as ex:
        assert larkd.execute(core, agent, 'D1', _opt(f)) == (True, '已执行')
    ex.assert_called_once()


def test_watch_continues_once_the_precheck_passes(tmp_path):
    f = tmp_path / 'secret.flag'
    with mock.patch.object(larkd, '_execute'):
        larkd.execute(core, agent, 'D1', _opt(f, auto_continue=True))
    with mock.patch.object(larkd, '_execute', return_value=(True, '已派')) as ex:
        assert larkd.auto_continue_tick(core, agent) == []         # still missing: keep waiting
        f.write_text('ok')
        assert larkd.auto_continue_tick(core, agent) == [('D1', True, '已派')]
        assert larkd.auto_continue_tick(core, agent) == []         # not run twice
    o = ex.call_args.args[3]
    assert o['actions'][0]['text'] == '实跑' and 'precheck' not in o
    assert 'auto_continue' not in _it()


def test_watch_gives_up_after_three_days(tmp_path):
    with mock.patch.object(larkd, '_execute'):
        larkd.execute(core, agent, 'D1', _opt(tmp_path / 'never', auto_continue=True))
    with core.locked():
        db = core.load()
        db['items'][0]['auto_continue']['since'] = '2020-01-01 00:00'
        core.save(db)
    assert larkd.auto_continue_tick(core, agent)[0][:2] == ('D1', False)
    it = _it()
    assert it['status'] == 'todo' and it['unread'] and 'auto_continue' not in it


def test_picking_something_else_drops_the_parked_option(tmp_path):
    with mock.patch.object(larkd, '_execute'):
        larkd.execute(core, agent, 'D1', _opt(tmp_path / 'never', auto_continue=True))
    assert larkd.execute(core, agent, 'D1', {'label': '先放着', 'actions': [{'type': 'note', 'text': '不跑了'}]})[0]
    assert 'auto_continue' not in _it()

"""A reply that didn't go out must not leave the item in Waiting (ported from test_dbox_exec_fail)."""
from __future__ import annotations

from unittest import mock

import pytest

from dbox.engine import agent, core, larkd

OPT = {'label': '回 Bob', 'actions': [{'type': 'reply', 'text': 'hi', 'files': ['/tmp/a.csv']},
                                     {'type': 'status', 'to': 'waiting'}]}


@pytest.fixture(autouse=True)
def _item():
    with core.locked():
        core.save({'items': [{'id': 'D1', 'title': 't', 'status': 'waiting', 'priority': 'P1',
                              'history': [], 'created': core.ts()}], 'next_id': 2})
    with mock.patch.object(core, 'reply_target', return_value={'mid': 'om_1'}):
        yield


def _it():
    return core.load()['items'][0]


def test_web_failure_goes_back_to_todo():
    with mock.patch.object(core, 'send_reply_any', return_value=(False, '找不到这个会话的名字', 'web')):
        ok, msg = larkd.execute(core, None, 'D1', OPT, surface='终端新版')
    assert not ok and msg.startswith('EXTERNAL:')
    it = _it()
    assert it['status'] == 'todo' and it['unread']
    notes = [h['note'] for h in it['history']]
    assert any('执行失败（终端新版）' in n and '找不到这个会话的名字' in n and 'EXTERNAL' not in n for n in notes)
    assert '等对方 → 轮到我：选项没执行成功，要你处理' in notes


def test_api_failure_from_todo_stays_todo():
    with core.locked():
        db = core.load()
        db['items'][0]['status'] = 'todo'
        core.save(db)
    with mock.patch.object(core, 'send_reply_any', return_value=(False, 'boom', 'api')):
        assert not larkd.execute(core, None, 'D1', OPT)[0]
    it = _it()
    assert it['status'] == 'todo' and len(it['history']) == 1


def test_success_still_applies_status():
    with mock.patch.object(core, 'send_reply_any', return_value=(True, 'om_ok', 'api')), \
            mock.patch.object(larkd.threading, 'Thread'):
        assert larkd.execute(core, None, 'D1', OPT)[0]
    assert _it()['status'] == 'waiting'


def _gen_consumed():
    with agent._conn() as c:
        return [r[0] for r in c.execute("SELECT IFNULL(consumed,0) FROM generations WHERE item_id='D1' ORDER BY id")]


def test_success_consumes_the_options_failure_keeps_them():
    """An option that was carried out must not be offered again (a reply already sent)."""
    agent.cache_put('D1', agent.basis(_it()), {'summary': 's', 'situation': 's', 'options': [OPT]}, now_ts=core.ts())
    with mock.patch.object(core, 'send_reply_any', return_value=(False, 'boom', 'api')):
        assert not larkd.execute(core, None, 'D1', OPT)[0]
    assert _gen_consumed() == [0]
    with mock.patch.object(core, 'send_reply_any', return_value=(True, 'om_ok', 'api')), \
            mock.patch.object(larkd.threading, 'Thread'):
        assert larkd.execute(core, None, 'D1', OPT)[0]
    assert _gen_consumed() == [1]
    assert agent.cache_latest('D1') is not None          # the summary stays readable; only the options are used up

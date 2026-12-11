"""Whatever an agent run would post is held until I approve it (12-11).

A colleague asked for this after agent comments on tickets reached the support
team unreviewed; the same day a run started two topics in a group the support
team is not in. The run hook holds the command, the item shows it as an option
with the full text and target, and picking that option sends it as written.
"""
from __future__ import annotations

import io
import json
from unittest import mock

import pytest

from dbox.engine import agent, core, larkd, postgate, sendguard

NO_TOPIC = 'oc_no_topics_here'


@pytest.fixture(autouse=True)
def _cfg(reconfigure):
    reconfigure(send={'web_plugin': '', 'review': True, 'no_new_topics': [NO_TOPIC]})
    with core.locked():
        core.save({'items': [{'id': 'D1', 'title': 't', 'status': 'todo', 'priority': 'P1',
                              'history': [], 'created': core.ts()}], 'next_id': 2})
    with mock.patch.object(postgate, 'chat_name', return_value='某个群'):
        yield


def _gate(cmd, cwd=None):
    return postgate.gate(cmd, 'D1', '7', cwd)


def test_a_chat_message_is_held_not_sent():
    msg = _gate('lark-cli im +messages-send --chat-id oc_a --text "Hi team, the fix is live"')
    assert msg and '待审外发 #1' in msg and '群「某个群」' in msg
    h = postgate.held_for('D1')[0]
    assert h['text'] == 'Hi team, the fix is live' and h['run'] == '7' and h['kind'] == 'lark'


def test_a_note_to_myself_is_not_held():
    assert _gate('lark-cli im +messages-send --user-id ou_me_cli --text done') is None
    assert postgate.held_for('D1') == []


def test_a_new_topic_in_a_no_topic_chat_is_refused():
    msg = _gate(f'lark-cli im +messages-send --chat-id {NO_TOPIC} --text "Hi support team"')
    assert '不能开新话题' in msg and postgate.held_for('D1') == []


def test_reads_are_not_posts():
    for cmd in ('gh pr view 12 --json state', 'gh api repos/o/r/pulls/1', 'gh api -X GET repos/o/r/issues',
                'curl -s -u a:b https://x.atlassian.net/rest/api/3/issue/PS-1?fields=comment',
                "curl -s -X POST https://x.atlassian.net/rest/api/3/search/jql -d '{\"jql\":\"k=PS-1\"}'",
                'lark-cli im +chat-messages-list --chat-id oc_a', 'git push origin feat/x',
                'gh api graphql -f query="query { viewer { login } }"'):
        assert _gate(cmd) is None, cmd
    assert postgate.held_for('D1') == []


def test_github_writes_are_held_with_their_text(tmp_path):
    body = tmp_path / 'body.md'
    body.write_text('Root cause: X. Verified on test8.')
    assert _gate(f'gh pr comment 12 -R org/repo --body-file {body}')
    assert _gate('gh pr create --base develop --title "Fix X" --body "Fixes X" --reviewer someone')
    assert _gate("gh api -X POST repos/org/repo/issues/3/comments -f body='hello'")
    a, b, c = postgate.held_for('D1')
    assert 'org/repo pr comment 12' in a['target'] and 'Verified on test8' in a['text']
    assert '标题：Fix X' in b['text'] and '请评审：someone' in b['text']
    assert 'body: hello' in c['text']


def test_what_i_review_is_what_goes_out(tmp_path):
    body = tmp_path / 'c.json'
    body.write_text(json.dumps({'body': {'type': 'doc', 'content': [{'type': 'paragraph', 'content': [
        {'type': 'text', 'text': 'Fixed in v1.2, please ask the merchant to resync.'}]}]}}))
    _gate(f'curl -s -X POST -H "Content-Type: application/json" -d @{body} '
          'https://x.atlassian.net/rest/api/3/issue/PS-9/comment', cwd=str(tmp_path))
    body.write_text('{"body": "something else"}')          # the agent changes the file after the hold
    h = postgate.held_for('D1')[0]
    assert h['kind'] == 'jira' and 'PS-9' in h['target'] and 'please ask the merchant' in h['text']
    assert str(body) not in h['command'] and 'held/1/' in h['command']
    assert 'please ask the merchant' in open(h['command'].split('-d @')[1].split()[0]).read()


def test_a_script_that_posts_from_inside_is_refused(tmp_path):
    s = tmp_path / 'post.py'
    s.write_text("import requests\nrequests.post('https://x.atlassian.net/rest/api/3/issue/PS-1/comment', json={})\n")
    assert '脚本里对外发东西' in _gate(f'python3 {s}')
    assert '脚本里对外发东西' in _gate("python3 - <<'EOF'\nimport subprocess\nsubprocess.run(['gh','pr','comment','1'])\nEOF")
    r = tmp_path / 'read.py'
    r.write_text("import requests\nprint(requests.get('https://x.atlassian.net/rest/api/3/issue/PS-1').json())\n")
    assert _gate(f'python3 {r}') is None


def test_review_off_lets_posts_through_but_keeps_the_topic_ban(reconfigure):
    reconfigure(send={'web_plugin': '', 'review': False, 'no_new_topics': [NO_TOPIC]})
    assert _gate('gh pr comment 1 --body hi') is None
    assert _gate(f'lark-cli im +messages-send --chat-id {NO_TOPIC} --text hi')


def test_the_run_hook_blocks_with_exit_2(monkeypatch, capsys):
    monkeypatch.setenv('DBOX_RUN_ID', '7')
    monkeypatch.setenv('DBOX_ITEM', 'D1')
    ev = {'tool_name': 'Bash', 'tool_input': {'command': 'gh issue comment 5 --body "done"'}, 'cwd': '/tmp'}
    monkeypatch.setattr('sys.stdin', io.StringIO(json.dumps(ev)))
    assert sendguard._hook('pre') == 2
    assert '待审外发 #1' in capsys.readouterr().err


def test_held_posts_lead_the_options_and_picking_one_sends_it():
    postgate.hold("printf '{\"ok\": true}'", 'D1', '7', None, [{'kind': 'lark', 'target': 'chat:oc_a', 'text': 'hi'}])
    agent.cache_put('D1', agent.basis(core.load()['items'][0]),
                    {'summary': 's', 'situation': 's', 'options': [{'label': 'x', 'actions': [{'type': 'note', 'text': 'n'}]}]},
                    now_ts=core.ts())
    opts = agent.cache_get('D1', agent.basis(core.load()['items'][0]))['options']
    assert opts[0]['label'].startswith('审过后发出 #1') and '发到：群「某个群」' in opts[0]['actions'][0]['text']
    assert opts[1]['actions'] == [{'type': 'post_drop'}] and opts[2]['label'] == 'x'
    ok, _ = larkd.execute(core, agent, 'D1', opts[0])
    assert ok and postgate.get(1)['state'] == 'sent'
    assert any('已发出待审外发 #1' in h['note'] for h in core.load()['items'][0]['history'])
    assert postgate.with_held_options('D1', []) == []


def test_a_failed_send_is_reported_and_nothing_else_runs():
    postgate.hold("echo '{\"ok\": false, \"msg\": \"no permission\"}'", 'D1', '7', None,
                  [{'kind': 'lark', 'target': 'chat:oc_a', 'text': 'hi'}])
    ok, msg = larkd.execute(core, agent, 'D1', {'label': 'x', 'actions': [{'type': 'post', 'id': 1},
                                                                          {'type': 'status', 'to': 'done'}]})
    assert not ok and '没发出' in msg and postgate.get(1)['state'] == 'failed'
    assert core.load()['items'][0]['status'] == 'todo'


def test_dropping_held_posts():
    for _ in range(2):
        postgate.hold('true', 'D1', '7', None, [{'kind': 'github', 'target': 'o/r pr comment 1', 'text': 'x'}])
    assert larkd.execute(core, agent, 'D1', {'label': 'x', 'actions': [{'type': 'post_drop'}]})[0]
    assert postgate.held_for('D1') == [] and postgate.get(1)['state'] == 'dropped'


def test_full_hosting_never_sends_on_its_own():
    it = core.load()['items'][0]
    with mock.patch.object(core, 'reply_target', return_value={'mid': 'om_1', 'label': '话题'}):
        assert '先看过' in core.full_guard(it, {'label': 'x', 'actions': [{'type': 'reply', 'text': 'ok'}]})
        assert '本人看过' in core.full_guard(it, {'label': 'x', 'actions': [{'type': 'post', 'id': 1}]})


# ---------- 12-11: paths the first version did not cover ----------

def test_a_ps_ticket_comment_with_a_variable_url_is_held(tmp_path):
    body = tmp_path / 'c.json'
    body.write_text('{"body": "Fixed, please ask the merchant to resync."}')
    msg = _gate(f'J=https://x.atlassian.net/rest/api/2; curl -s -u "$U:$T" -X POST -H "Content-Type: application/json" '
                f'-d @{body} "$J/issue/PS-7/comment"', cwd=str(tmp_path))
    assert msg and '待审外发 #1' in msg
    h = postgate.held_for('D1')[0]
    assert h['kind'] == 'jira' and 'PS-7' in h['target'] and 'resync' in h['text']


def test_a_transition_through_an_unknown_base_is_held_when_the_host_is_named():
    cmd = ('BASE="$JIRA"; echo example.atlassian.net >/dev/null; '
           'curl -s -X POST "$BASE/rest/api/3/issue/PS-1/transitions" -d \'{"transition":{"id":"271"}}\'')
    assert _gate(cmd) and postgate.held_for('D1')[0]['kind'] == 'jira'


HELPER_BODY = "import requests\nrequests.post('https://x.atlassian.net/rest/api/2/issue/PS-1/comment', json={})\n"


def test_a_configured_ticket_helper_is_held_only_with_apply(reconfigure, tmp_path):
    reconfigure(send={'web_plugin': '', 'review': True, 'no_new_topics': [], 'apply_helpers': ['ticket-helper.py']})
    helper = tmp_path / 'ticket-helper.py'
    helper.write_text(HELPER_BODY)
    assert _gate(f'python3 {helper} comment PS-1 "hello"') is None          # dry-run only prints
    assert _gate(f'python3 {helper} --apply comment PS-1 "Root cause: X (未验证)"')
    assert _gate(f"python3 {helper} --apply transition PS-1 'Pending_CSC'")
    a, b = postgate.held_for('D1')
    assert a['kind'] == 'jira' and '未验证' in a['text'] and a['target'].startswith('ticket-helper comment PS-1')
    assert 'transition' in b['target']


def test_an_unconfigured_helper_that_posts_inside_is_refused_not_passed(tmp_path):
    helper = tmp_path / 'ticket-helper.py'
    helper.write_text(HELPER_BODY)
    assert '脚本里对外发东西' in _gate(f'python3 {helper} --apply comment PS-1 "hi"')
    assert postgate.held_for('D1') == []


def test_other_lark_writes_are_held():
    for cmd in ('lark-cli mail +send --to a@b.com --subject s --body x --confirm-send',
                'lark-cli mail +draft-send --draft-id d1',
                'lark-cli task +comment --task-id t1 --content "done"',
                'lark-cli task +create --summary x --assignee ou_x',
                'lark-cli calendar +create --summary sync --attendee-ids ou_x',
                'lark-cli drive +add-comment --url https://x.larksuite.com/docx/abc --content hi',
                'lark-cli base +record-update --base-token b --table-id t --record-id r --json \'{"状态":"已上线"}\'',
                'lark-cli im +chat-create --name x --users ou_a'):
        assert _gate(cmd), cmd
    assert len(postgate.held_for('D1')) == 8


def test_lark_reads_and_drafts_are_not_held():
    for cmd in ('lark-cli mail +send --to a@b.com --subject s --body x',           # draft only
                'lark-cli mail +triage --query x', 'lark-cli task +get-my-tasks',
                'lark-cli calendar +agenda', 'lark-cli drive +list-comments --url u',
                'lark-cli base +record-list --base-token b --table-id t', 'lark-cli im +chat-messages-list --chat-id oc_a'):
        assert _gate(cmd) is None, cmd


def test_web_plugin_json_mode_is_held(reconfigure):
    reconfigure(send={'web_plugin': '/opt/homebrew/bin/python3 /opt/dbox-web/dbox_web.py json', 'review': True,
                      'no_new_topics': [NO_TOPIC]})
    assert _gate("echo '{\"chat\":\"Ops\",\"text\":\"hi\"}' | python3 /opt/dbox-web/dbox_web.py json")
    assert postgate.held_for('D1')[0]['kind'] == 'web'


def test_wget_and_httpie_posts_are_held():
    assert _gate('wget --post-data=\'{"body":"x"}\' https://x.atlassian.net/rest/api/2/issue/PS-1/comment')
    assert _gate('http POST https://api.github.com/repos/o/r/issues/1/comments body=hi')
    assert _gate('wget -qO- https://x.atlassian.net/rest/api/2/issue/PS-1') is None


def test_writing_a_file_whose_text_mentions_a_post_is_not_a_post():
    cmd = ("cat >> notes.md <<'EOF'\ncurl -X POST https://x.atlassian.net/rest/api/2/issue/PS-1/comment -d x\n"
           "lark-cli im +messages-send --chat-id oc_a --text hi\nEOF\necho done")
    assert _gate(cmd) is None and postgate.held_for('D1') == []


def test_a_heredoc_run_by_an_interpreter_that_posts_is_refused():
    cmd = ("python3 - <<'EOF'\nimport requests\n"
           "requests.post('https://x.atlassian.net/rest/api/2/issue/PS-1/comment', json={'body': 'x'})\nEOF")
    assert '脚本里对外发东西' in (_gate(cmd) or '')


def _hook_run(ev, monkeypatch):
    monkeypatch.setenv('DBOX_RUN_ID', '7')
    monkeypatch.setenv('DBOX_ITEM', 'D1')
    monkeypatch.setattr('sys.stdin', io.StringIO(json.dumps(ev)))
    err = io.StringIO()
    monkeypatch.setattr('sys.stderr', err)
    return sendguard.main(['hook', 'pre']), err.getvalue()


def test_mcp_writes_to_chat_tickets_and_alerts_are_refused(monkeypatch):
    for name in ('mcp__lark-mcp__im_v1_message_create', 'mcp__grafana__create_incident',
                 'mcp__newrelic__acknowledge_incident', 'mcp__github__add_issue_comment'):
        rc, err = _hook_run({'tool_name': name, 'tool_input': {'content': 'x'}}, monkeypatch)
        assert rc == 2 and '决策箱没有执行' in err, name


def test_mcp_reads_and_local_writes_pass(monkeypatch):
    for name in ('mcp__grafana__query_loki_logs', 'mcp__newrelic__run_nrql_query', 'mcp__git__git_commit',
                 'mcp__claude_ai_Claude_Docs__update', 'mcp__lark-mcp__im_v1_message_list'):
        rc, _ = _hook_run({'tool_name': name, 'tool_input': {}}, monkeypatch)
        assert rc == 0, name


def test_browser_typing_on_chat_or_ticket_pages_is_refused(monkeypatch):
    nav = {'tool_name': 'mcp__playwright-chrome__browser_navigate',
           'tool_input': {'url': 'https://example.sg.larksuite.com/messenger/'}}
    assert _hook_run(nav, monkeypatch)[0] == 0
    assert _hook_run({'tool_name': 'mcp__playwright-chrome__browser_snapshot', 'tool_input': {}}, monkeypatch)[0] == 0
    rc, err = _hook_run({'tool_name': 'mcp__playwright-chrome__browser_type', 'tool_input': {'text': 'Hi CSC'}}, monkeypatch)
    assert rc == 2 and '网页里只做读取' in err
    other = {'tool_name': 'mcp__playwright-chrome__browser_navigate', 'tool_input': {'url': 'https://apollo.shub.us/'}}
    assert _hook_run(other, monkeypatch)[0] == 0
    assert _hook_run({'tool_name': 'mcp__playwright-chrome__browser_click', 'tool_input': {'ref': 'e1'}}, monkeypatch)[0] == 0


def test_the_hook_fails_closed_on_a_post_when_the_gate_breaks(monkeypatch):
    with mock.patch.object(postgate, 'gate', side_effect=RuntimeError('boom')):
        rc, err = _hook_run({'tool_name': 'Bash', 'tool_input': {
            'command': 'curl -X POST https://x.atlassian.net/rest/api/2/issue/PS-1/comment -d x'}}, monkeypatch)
        assert rc == 2 and '闸出错' in err
        rc, _ = _hook_run({'tool_name': 'Bash', 'tool_input': {'command': 'ls -la'}}, monkeypatch)
        assert rc == 0


def test_the_hook_fails_closed_on_a_configured_helper_when_the_gate_breaks(reconfigure, monkeypatch):
    reconfigure(send={'web_plugin': '', 'review': True, 'no_new_topics': [], 'apply_helpers': ['ticket-helper.py']})
    with mock.patch.object(postgate, 'gate', side_effect=RuntimeError('boom')):
        rc, err = _hook_run({'tool_name': 'Bash', 'tool_input': {
            'command': 'python3 /opt/t/ticket-helper.py --apply comment PS-1 hi'}}, monkeypatch)
        assert rc == 2 and '闸出错' in err


def test_mcp_matcher_is_in_the_run_settings():
    pre = sendguard.hook_settings()['hooks']['PreToolUse']
    assert {m['matcher'] for m in pre} == {'Bash', 'mcp__.*'}


# ---------- scheduled jobs hold through the CLI (12-11) ----------

def test_cli_hold_stores_the_post_and_shows_it_on_the_item(capsys):
    agent.cache_put('D1', agent.basis(core.find(core.load(), 'D1')),
                    {'summary': 's', 'situation': 'x', 'options': [{'label': '旧选项', 'actions': []}]})
    rc = postgate.main(['hold', '--item', 'D1', '--run', 'rotation-report', '--',
                        'lark-cli', 'im', '+messages-send', '--chat-id', 'oc_team', '--markdown', 'weekly progress'])
    assert rc == 0 and 'held #1' in capsys.readouterr().out
    h = postgate.held_for('D1')[0]
    assert h['run'] == 'rotation-report' and h['text'] == 'weekly progress' and h['target'] == 'chat:oc_team'
    it = core.find(core.load(), 'D1')
    assert it['status'] == 'todo' and '暂存待审外发 #1' in it['history'][-1]['note']
    opts = agent.cache_get('D1', agent.basis(it))['options']
    assert opts[0]['actions'][0] == {'type': 'post', 'id': 1, 'text': mock.ANY} and opts[-1]['label'] == '旧选项'


def test_cli_hold_takes_one_whole_shell_command():
    assert postgate.main(['hold', '--item', 'D1', '--run', 'r', '--',
                          'gh api -X POST repos/o/r/pulls/3/comments/9/replies -f body="fixed in abc"']) == 0
    h = postgate.held_for('D1')[0]
    assert h['kind'] == 'github' and 'fixed in abc' in h['text']


def test_cli_hold_with_unparsed_shape_uses_given_target_and_text(tmp_path):
    body = tmp_path / 'record.json'
    body.write_text('{"状态":"进行中"}')
    assert postgate.main(['hold', '--item', 'D1', '--run', 'daily-status', '--target', '团队日报 Base',
                          '--text-file', str(body), '--', f'lark-cli base +record-upsert --json @{body}']) == 0
    h = postgate.held_for('D1')[0]
    assert h['target_name'] == '团队日报 Base' and '进行中' in h['text']
    body.write_text('changed later')                # the review shows (and release sends) the copy taken at hold time
    assert str(body) not in h['command']


def test_cli_hold_refuses_a_script_that_posts_inside(tmp_path):
    s = tmp_path / 'post.py'
    s.write_text("import requests\nrequests.post('https://x.atlassian.net/rest/api/3/issue/PS-1/comment')\n")
    assert postgate.main(['hold', '--item', 'D1', '--run', 'r', '--', f'python3 {s}']) == 2
    assert postgate.held_for('D1') == []


def test_cli_held_post_released_in_dry_run_is_not_sent(monkeypatch):
    postgate.main(['hold', '--item', 'D1', '--run', 'r', '--no-surface', '--',
                   'lark-cli im +messages-send --chat-id oc_team --text hello'])
    monkeypatch.setenv('DBOX_DRYRUN_SEND', '1')
    with mock.patch.object(postgate.subprocess, 'run') as run:
        ok, msg = postgate.release(1)
    assert ok and not run.called and postgate.get(1)['state'] == 'sent'


def test_a_scheduled_jobs_agent_hold_shows_on_the_item_at_once(monkeypatch):
    monkeypatch.setenv('DBOX_SURFACE_HELD', '1')
    assert '待审外发 #1' in postgate.gate('gh pr comment 5 --body "done"', 'D1', 'ps-ship-own-1', None)
    it = core.find(core.load(), 'D1')
    assert agent.cache_get('D1', agent.basis(it))['options'][0]['actions'][0]['id'] == 1


def test_a_syntax_check_of_a_script_that_posts_is_not_refused(tmp_path):
    s = tmp_path / 'post.sh'
    s.write_text('lark-cli im +messages-send --chat-id oc_a --text hi\n')
    p = tmp_path / 'post.py'
    p.write_text("import subprocess\nsubprocess.run(['lark-cli', 'im', '+messages-send', '--chat-id', 'oc_a'])\n")
    assert _gate(f'bash -n {s}') is None and _gate(f'python3 -m py_compile {p}') is None
    assert '脚本里对外发' in _gate(f'bash {s}') and '脚本里对外发' in _gate(f'python3 {p}')


def test_without_the_flag_an_agent_run_hold_does_not_touch_the_item():
    postgate.gate('gh pr comment 5 --body "done"', 'D1', '7', None)
    assert core.find(core.load(), 'D1')['history'] == []


def test_a_body_built_in_the_same_command_is_shown_from_its_source(tmp_path):
    (tmp_path / 'c.txt').write_text('Hi CSC, the merchant should resync once v1.2 is out.')
    (tmp_path / 'c.json').write_text('{"body": "an old draft from an earlier try"}')
    cmd = (f"cd {tmp_path} && jq -n --rawfile b c.txt '{{body:$b}}' > c.json && curl -s -u u:p -H 'Content-Type: "
           f"application/json' -X POST https://x.atlassian.net/rest/api/2/issue/PS-7/comment --data @{tmp_path}/c.json")
    assert '待审外发 #1' in postgate.gate(cmd, 'D1', '7', '/')
    h = postgate.get(1)
    assert h['target_name'] == 'Jira PS-7 加评论'
    assert 'should resync once v1.2' in h['text'] and 'old draft' not in h['text'] and '@' not in h['text']
    assert f'{tmp_path}/c.json' in h['command']                      # made fresh by jq when it runs
    assert ' c.txt ' not in h['command'] and 'held/1/1-c.txt' in h['command']
    (tmp_path / 'c.txt').write_text('changed after review')
    assert 'should resync' in open(h['command'].split('--rawfile b ')[1].split()[0]).read()
    assert '正文：\nHi CSC' in postgate.review_text(h)


def test_a_post_whose_text_cannot_be_read_is_refused(tmp_path):
    msg = postgate.gate('curl -s -X POST https://x.atlassian.net/rest/api/2/issue/PS-7/comment --data @/nope/c.json',
                        'D1', '7', str(tmp_path))
    assert '正文读不出来' in msg and 'Jira PS-7 加评论' in msg and postgate.held_for('D1') == []


def test_a_heredoc_body_and_a_payload_file_are_shown(tmp_path):
    cmd = (f"cd {tmp_path}; cat > note.md <<'EOF'\nChecked on test41: 403 owner_only.\nEOF\n"
           f"gh pr comment 7 --repo org/repo --body-file {tmp_path}/note.md")
    (tmp_path / 'note.md').write_text('stale text from an earlier try')
    assert '待审外发' in postgate.gate(cmd, 'D1', '7', '/')
    (tmp_path / 'payload.json').write_text('{"fields": {"Status": "Done"}}')
    assert '待审外发' in postgate.gate(f'lark-cli im messages forward --message-id om_1 --json @{tmp_path}/payload.json', 'D1', '7', '/')
    a, b = postgate.held_for('D1')
    assert 'Checked on test41: 403 owner_only.' in a['text'] and 'stale text' not in a['text']
    assert 'fields.Status：Done' in b['text'] and '参数：' in b['text']        # payload read as fields, not raw JSON


def test_a_loop_or_a_variable_file_is_refused():
    loop = 'for r in a b; do\n  gh pr comment 1 --repo o/r --body-file "/tmp/p-$r.md"\ndone'
    assert '循环或用变量' in postgate.gate(loop, 'D1', '7', '/')
    assert '循环或用变量' in postgate.gate('curl -X POST https://x.atlassian.net/rest/api/2/issue/PS-1/comment -d "@/tmp/c-$K.json"', 'D1', '7', '/')
    assert postgate.held_for('D1') == []


# ---- 12-11: what I review is all of what goes out ----

def test_a_long_post_is_shown_whole_and_a_handled_one_says_so():
    long = '第一段。\n' + '很长的说明' * 600 + '\n最后一句在这里。'
    r = {'target': 't', 'target_name': '私聊 甲', 'text': long, 'command': 'lark-cli im +messages-send', 'state': 'held'}
    shown = postgate.review_text(r)
    assert '最后一句在这里。' in shown and '共 ' not in shown
    assert '已发出' in postgate.review_text(dict(r, state='sent')) and '不会再发' in postgate.review_text(dict(r, state='sent'))


def test_a_json_payload_is_read_as_fields_with_real_line_breaks(tmp_path):
    (tmp_path / 'p.json').write_text(json.dumps({'Description': 'Hi team,\nall dates are delivered.\n\nThis task is closed.',
                                                 'Status': 'Done'}))
    cmd = (f'lark-cli base +record-upsert --as user --base-token B --table-id tblX --record-id recY '
           f'--json @{tmp_path}/p.json')
    assert '待审外发' in postgate.gate(cmd, 'D1', '7', '/')
    h = postgate.held_for('D1')[0]
    assert h['target_name'] == '多维表格 表 tblX 记录 recY 改记录'
    assert '〔Description〕\nHi team,\nall dates are delivered.\n\nThis task is closed.' in h['text']
    assert 'Status：Done' in h['text'] and '\\n' not in h['text']
    assert postgate.with_held_options('D1', [])[0]['label'] == f"审过后发出 #{h['id']}：多维表格 表 tblX 记录 recY 改记录"


def test_an_inline_bitable_payload_is_shown_as_its_fields():
    cmd = "lark-cli base +record-update --base-token B --table-id tblX --record-id recY --json '{\"Status\":\"Done\"}'"
    assert '待审外发' in postgate.gate(cmd, 'D1', '7', '/')
    h = postgate.held_for('D1')[0]
    assert h['text'] == 'Status：Done' and '--base-token' not in h['text']


def test_every_held_post_stays_on_the_item_past_the_option_cap():
    from dbox.agents import options as options_mod
    for n in range(5):
        postgate.gate(f'gh pr comment {n + 1} --repo o/r --body "reply {n}"', 'D1', '7', '/')
    raw = postgate.with_held_options('D1', [{'label': f'agent 选项 {k}'} for k in range(4)])
    shown = options_mod.normalize(raw)
    posts = [o for o in shown if o['actions'] and o['actions'][0]['type'] in ('post', 'post_drop')]
    assert len(posts) == 6                                       # 5 held + "send none of them"
    assert [o['title'] for o in shown if not o['actions']] == ['agent 选项 0', 'agent 选项 1', 'agent 选项 2']


def test_the_screen_shows_a_held_post_as_it_is_now_not_as_stored():
    import os
    from dbox import db as db_mod
    postgate.gate('gh pr comment 5 --repo o/r --body "old text"', 'D1', '7', '/')
    pid = postgate.held_for('D1')[0]['id']
    conn = db_mod.connect(os.path.dirname(postgate.S.agent_db))      # the connection the screen reads options through
    assert os.path.samefile(os.path.join(os.path.dirname(postgate.S.agent_db), 'agent.db'), postgate.S.agent_db)
    conn.execute("INSERT INTO generations(item_id, basis_hash, kind, options_json, created_at) VALUES ('D1','h',?,?, 'now')",
                 (db_mod.SUGGEST_KIND, json.dumps(postgate.with_held_options('D1', []))))
    conn.execute("UPDATE held_posts SET text='fixed text', state='sent' WHERE id=?", (pid,))
    conn.commit()
    act = db_mod.latest_generation(conn, 'D1')['options'][0]['actions'][0]
    body = act['text'].split('命令（审过后原样执行）')[0]
    assert 'fixed text' in body and 'old text' not in body and '已发出' in body


def test_the_command_is_shown_whole_too():
    cmd = 'gh pr comment 5 --repo o/r --body "' + 'x' * 900 + ' END"'
    r = {'target': 't', 'target_name': 'o/r pr comment 5', 'text': 'hi', 'command': cmd, 'state': 'held'}
    assert postgate.review_text(r).endswith(' END"')


def test_text_read_from_raw_arguments_is_not_cut():
    words = ' '.join(f'w{k}' for k in range(800)) + ' LAST'
    assert '待审外发' in postgate.gate(f'lark-cli drive +add-comment --doc D --content "{words}"', 'D1', '7', '/')
    assert postgate.held_for('D1')[0]['text'].endswith('LAST')


def test_where_a_limit_cuts_it_says_so_and_where_to_read_it_all():
    long = 'a' * 50 + 'TAIL'
    r = {'id': 25, 'target': 't', 'target_name': 'Jira PS-1 加评论', 'text': long, 'command': 'c', 'state': 'held'}
    shown = postgate.review_text(r, limit=20)
    assert 'TAIL' not in shown and '正文已截断：共 54 字' in shown and 'dbox 审阅页' in shown and 'dbox held 25' in shown
    assert postgate.clip('short', 20) == 'short'
    assert '正文已截断' in postgate.clip(long, 20, 25) and postgate.clip(long, 20, 25).startswith('a' * 20)


def test_show_prints_one_held_post_uncut():
    postgate.gate('gh pr comment 5 --repo o/r --body "' + '长' * 3000 + '尾"', 'D1', '7', '/')
    pid = postgate.held_for('D1')[0]['id']
    out = postgate.show(pid)
    assert out.startswith(f'#{pid} · D1 · run 7 · 待审') and '长' * 3000 + '尾' in out and '截断' not in out
    assert postgate.show(99999) is None


def test_a_lark_card_says_when_a_held_post_was_cut():
    gen = {'situation': 's', 'options': [{'label': '审过后发出 #3：群「甲」', 'actions': [
        {'type': 'post', 'id': 3, 'text': '发到：群「甲」\n正文：\n' + '字' * 2500 + '尾巴'}]}]}
    it = {'id': 'D1', 'title': 't', 'status': 'todo', 'priority': 'P1'}
    md = json.dumps(larkd.decision_card(core, it, gen), ensure_ascii=False)
    assert '尾巴' not in md and '正文已截断' in md and 'dbox 审阅页' in md and 'dbox held 3' in md
    short = dict(gen, options=[{'label': 'x', 'actions': [{'type': 'post', 'id': 3, 'text': '发到：群\n正文：\n短正文'}]}])
    md = json.dumps(larkd.decision_card(core, it, short), ensure_ascii=False)
    assert '短正文' in md and '截断' not in md

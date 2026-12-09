"""Structured run reports (ported from the legacy test_dbox_agent_structured)."""
from __future__ import annotations

import json

from dbox.engine import agent

VALID = {
    'summary': '已完成本次结构化回传核查',
    'done': ['读取日志'],
    'findings': ['预算耗尽，没有完整报告'],
    'proposed': [],
    'next': '按 r 续跑',
    'continue_with': '',
    'status_suggest': 'todo',
}


def test_normalize_accepts_complete_report_and_bounds_lists():
    clean, error = agent.normalize_run_report(dict(VALID, done=[str(i) for i in range(120)]))
    assert error is None
    assert len(clean['done']) == 100


def test_normalize_rejects_missing_or_invalid_fields():
    report = dict(VALID)
    del report['findings']
    clean, error = agent.normalize_run_report(report)
    assert clean is None and 'findings' in error
    clean, error = agent.normalize_run_report(dict(VALID, status_suggest='invalid'))
    assert clean is None and 'status_suggest' in error


def test_stream_result_accepts_whitespace_and_rejects_other_events():
    assert agent.stream_result('  {"type": "result", "subtype": "success"}\n')['subtype'] == 'success'
    assert agent.stream_result('{"type":"assistant"}') is None


def test_structured_output_accepts_result_json_string():
    event = {'type': 'result', 'result': json.dumps(VALID, ensure_ascii=False)}
    assert agent.structured_from_result(event) == VALID


def test_budget_failure_is_structured_and_explicit():
    clean, error = agent.normalize_run_report(agent.failure_report('error_max_budget_usd', 'model-x', None, 11.25))
    assert error is None
    assert clean['error_code'] == 'budget_exceeded'
    assert '预算' in clean['summary']
    assert clean['status_suggest'] == 'todo'


def test_recover_report_only_returns_schema_valid_report(tmp_path):
    path = tmp_path / 'run.jsonl'
    path.write_text(
        json.dumps({'type': 'assistant', 'message': {'content': [
            {'type': 'tool_use', 'name': 'StructuredOutput', 'input': {'summary': '坏的中间结果'}}]}}, ensure_ascii=False) + '\n'
        + json.dumps({'type': 'result', 'subtype': 'success', 'structured_output': VALID}, ensure_ascii=False) + '\n',
        encoding='utf-8')
    assert agent.recover_report(str(path))['summary'] == VALID['summary']

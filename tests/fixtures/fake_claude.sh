#!/bin/sh
# Stands in for the `claude` CLI in tests (config key `claude.cli`): consumes
# the prompt on stdin, ignores every flag, and prints one fixed
# `--output-format json` envelope. Tests must never reach a real model, and a
# nested `claude` call from the test process is forbidden outright.
#
# The option set is deliberately imperfect, so the validator in
# dbox/agents/generate.py has something to do: 4 options (one over the cap),
# one title well past 24 display columns, one action with an unknown type, and
# one option whose only action is invalid (`due` that isn't a date).
cat >/dev/null
cat <<'JSON'
{
  "type": "result",
  "is_error": false,
  "total_cost_usd": 0.0123,
  "structured_output": {
    "summary": "对方已经给了方案，等你拍板，拖了两天。",
    "situation": "等你在两个方案里选一个",
    "options": [
      {
        "label": "按对方给的方案直接回复确认，顺手把这件事标成完成",
        "why": "方案满足要求，没有需要再确认的地方",
        "confidence": 0.82,
        "actions": [
          {"type": "reply", "text": "就按这个方案来，我这边没问题。"},
          {"type": "status", "to": "done"}
        ]
      },
      {
        "label": "先核实再定",
        "why": "还有一处口径没对齐",
        "confidence": 0.55,
        "actions": [
          {"type": "next", "text": "找数据同事核对口径"},
          {"type": "nonsense", "text": "这个动作类型不存在"}
        ]
      },
      {
        "label": "挂到下周再说",
        "confidence": 0.4,
        "actions": [{"type": "snooze", "text": "下周一"}]
      },
      {
        "label": "设个截止日",
        "actions": [{"type": "due", "text": "下周一"}]
      }
    ]
  }
}
JSON

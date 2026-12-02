#!/bin/sh
# The other thing a model does occasionally: answer in the right shape with
# placeholder content. dbox/agents/generate.py:is_degenerate() must throw this
# away instead of caching it as the item's considered opinion.
cat >/dev/null
cat <<'JSON'
{
  "type": "result",
  "is_error": false,
  "structured_output": {
    "summary": "test",
    "situation": "TBD",
    "options": [
      {"label": "test", "actions": [{"type": "note", "text": "test"}]},
      {"label": "-", "actions": [{"type": "note", "text": "-"}]}
    ]
  }
}
JSON

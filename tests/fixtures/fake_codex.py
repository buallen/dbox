#!/usr/bin/env python3
"""Stand-in for `codex exec`: records its argv, reads the prompt from stdin,
prints a transcript (which dbox must ignore) and writes the final answer to
the -o file — the same contract as the real Codex CLI."""
import json, os, sys
argv = sys.argv[1:]
prompt = sys.stdin.read()
log = os.environ.get("FAKE_CODEX_LOG")
if log:
    with open(log, "a") as f:
        f.write(json.dumps({"argv": argv, "prompt_head": prompt[:200]}, ensure_ascii=False) + "\n")
out = argv[argv.index("-o") + 1]
print("[codex] thinking…\n[codex] tokens used: 1234")   # transcript noise on stdout
answer = {"summary": "两边数字差 3 条", "situation": "等你决定怎么回",
          "options": [{"label": "回复对方差异明细", "why": "说清楚就能推进", "confidence": 0.8,
                       "actions": [{"type": "note", "text": "已核对差异"}]}]}
if "run" in os.environ.get("FAKE_CODEX_MODE", ""):
    answer = {"summary": "核对完成", "done": ["对比了两边数字"], "findings": [], "proposed": [], "next": []}
with open(out, "w") as f:
    json.dump(answer, f, ensure_ascii=False)

#!/usr/bin/env python3
"""Replays real `generations` rows from an `agent.db` through
`dbox.agents.options.normalize()`, to check the normalization rules hold up
against actual agent output rather than only the synthetic fixtures in
`tests/test_options.py`. Opens the database in SQLite's own read-only URI
mode so this can never write to a live decision-box database.

Usage: replay_generations.py --db PATH/TO/agent.db [--limit N]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dbox.agents import options as agent_options
from dbox.tui import layout


def _problem(normalized: list[dict]) -> str | None:
    if not normalized:
        return "normalize() 返回空列表"
    if len(normalized) > agent_options.MAX_OPTIONS:
        return f"选项数 {len(normalized)} 超过上限 {agent_options.MAX_OPTIONS}"
    recommended = [o for o in normalized if o.get("recommended")]
    if recommended != [normalized[0]]:
        return "recommended 不是恰好首项"
    for o in normalized:
        width = layout.display_width(str(o.get("title", "")))
        if width > agent_options.TITLE_DISPLAY_COLUMNS:
            return f"标题显示宽度 {width} 超过 {agent_options.TITLE_DISPLAY_COLUMNS}：{o.get('title')!r}"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, help="agent.db 路径（只读打开）")
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args(argv)

    db_path = Path(args.db).expanduser().resolve()
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT id, item_id, options_json FROM generations ORDER BY id DESC LIMIT ?",
            (args.limit,),
        ).fetchall()
    finally:
        conn.close()

    ok = 0
    for row in rows:
        try:
            raw_options = json.loads(row["options_json"] or "[]")
        except json.JSONDecodeError as exc:
            print(f"generation {row['id']} ({row['item_id']})：options_json 解析失败：{exc}", file=sys.stderr)
            continue
        normalized = agent_options.normalize(raw_options)
        problem = _problem(normalized)
        if problem:
            print(f"generation {row['id']} ({row['item_id']})：{problem}", file=sys.stderr)
            continue
        ok += 1

    print(f"ok {ok}/{len(rows)}")
    return 0 if ok == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())

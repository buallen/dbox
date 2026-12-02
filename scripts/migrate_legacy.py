#!/usr/bin/env python3
"""Migrate a legacy `~/bin/dbox` data directory's `items.json` into a new dbox
data directory. Watch entries missing `type` (see the D209 incident in
docs/migrate.md) are dropped and counted to stderr; the item itself is kept.

Usage:
    migrate_legacy.py --from <legacy_data_dir> --to <new_data_dir> [--dry-run] [--force]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def _drop_bad_watch(items: list[dict[str, Any]]) -> int:
    """Remove watch entries that aren't a dict with a `type`. Returns how many were dropped."""
    dropped = 0
    for item in items:
        watch = item.get("watch") or []
        cleaned = [w for w in watch if isinstance(w, dict) and w.get("type")]
        dropped += len(watch) - len(cleaned)
        item["watch"] = cleaned
    return dropped


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from", dest="src", required=True, help="legacy DBOX_HOME directory")
    parser.add_argument("--to", dest="dst", required=True, help="new dbox data directory")
    parser.add_argument("--dry-run", action="store_true", help="report only; write nothing")
    parser.add_argument("--force", action="store_true", help="overwrite an existing items.json at --to")
    args = parser.parse_args(argv)

    src_file = Path(args.src).expanduser() / "items.json"
    if not src_file.exists():
        print(f"源文件不存在：{src_file}", file=sys.stderr)
        return 1

    with src_file.open(encoding="utf-8") as f:
        data = json.load(f)
    items = data.get("items") or []

    dropped = _drop_bad_watch(items)
    if dropped:
        print(f"跳过 {dropped} 条缺 type 的坏 watch 记录", file=sys.stderr)

    print(f"迁移预览：{len(items)} 项（来自 {src_file}）")

    if args.dry_run:
        return 0

    dst_dir = Path(args.dst).expanduser()
    dst_file = dst_dir / "items.json"
    if dst_file.exists() and not args.force:
        print(f"目标已存在：{dst_file}（加 --force 覆盖）", file=sys.stderr)
        return 1

    dst_dir.mkdir(parents=True, exist_ok=True)
    tmp = dst_file.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    tmp.replace(dst_file)
    print(f"已写入 {dst_file}（{len(items)} 项）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Checks that `docs/config.md` documents every key in `dbox.config.DEFAULTS`
(plus the `items.<id>.*` per-item override schema). Exits 1 and prints the
missing keys if any config key has no matching mention in the doc.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dbox.config import DEFAULTS, _ITEM_OVERRIDE_SCHEMA  # noqa: E402


def _config_keys() -> list[str]:
    def flatten(d: dict, prefix: str = "") -> list[str]:
        out: list[str] = []
        for key, value in d.items():
            full = f"{prefix}.{key}" if prefix else key
            if isinstance(value, dict) and full != "items":
                out.extend(flatten(value, full))
            else:
                out.append(full)
        return out

    keys = flatten(DEFAULTS)
    keys += [f"items.{key}" for key in _ITEM_OVERRIDE_SCHEMA]
    return keys


def main() -> int:
    doc = (ROOT / "docs" / "config.md").read_text(encoding="utf-8")
    keys = _config_keys()
    missing = [key for key in keys if key not in doc]
    if missing:
        print("docs/config.md 缺少以下配置键：", file=sys.stderr)
        for key in missing:
            print(f"  - {key}", file=sys.stderr)
        return 1
    print(f"docs/config.md 覆盖全部 {len(keys)} 个配置键")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

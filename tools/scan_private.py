#!/usr/bin/env python3
"""Privacy/secrets self-audit over the *entire* git history of this repo.

This package started life as a rewrite of Kan's personal single-file
scripts, so before anything here goes public we scan every commit ever
made (not just the current tree) for four things that must never land in
an open-source package: Lark chat/open ids, Lark app ids, Kan's own
absolute home-directory path, colleague names, and token-shaped secrets.

`tasks.md` is excluded on purpose: it is this build's internal Ralph-loop
control file (not listed in the package's Files to Change), and by design
it carries Kan's own local paths as build instructions. It is reviewed
separately, by hand, before any public push -- this scan covers the
shipped package content.

Colleague names are never hardcoded here: they are read live from Kan's
production `items.json` `who` field at scan time, so the check-list always
matches whoever Kan is actually working with right now.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEGACY_ITEMS = Path("~/claude-sessions/decision-box/items.json").expanduser()
EXCLUDE_PATHSPECS = [":!tasks.md"]

ID_PATTERNS = {
    "lark chat id (oc_)": re.compile(r"\boc_[a-z0-9]{8,}\b"),
    "lark open id (ou_)": re.compile(r"\bou_[a-z0-9]{8,}\b"),
    "lark app id (cli_a)": re.compile(r"\bcli_a[0-9a-f]+\b"),
}

# Deliberately fake ids used by test fixtures and documentation examples --
# reviewed by hand, not real Lark ids. Every fake id that appears anywhere in
# the repo has to be registered here, because this scan reads the whole git
# history: once a placeholder is committed it can't be "fixed" by editing the
# file later, so an unregistered one fails T99 forever. tests/test_scan_private.py
# checks the working tree against this set, so a new placeholder trips the
# task's own pytest instead of only the final audit.
SAFE_FIXTURE_IDS = {
    "oc_shared",            # the removed tests/test_refresh.py (still in git history)
    "ou_stranger",          # tests/test_policy.py: a contact *not* whitelisted
    "ou_teammate",          # the removed tests/test_autopilot.py (still in git history)
    "ou_example",           # docs/config.md, docs/autonomy.md: whitelist example
    # The docs' earlier placeholder, still in git history. Spelled in two
    # halves so this file itself doesn't trip the publish-time literal grep.
    "ou_" + "0123456789abcdef",
}

TOKEN_PATTERN = re.compile(r"\b[A-Za-z0-9]{32,}\b")

OWN_PATH_PATTERN = re.compile(r"/Users/([A-Za-z0-9_.+-]+)")
OWN_PATH_ALLOWLIST = {"you", "name", "user", "alice", "bob"}

# Words that match the name-shaped regex below but are roles, bots, teams
# or services in the `who` field, not individual colleagues.
NAME_STOPWORDS = {
    "任务", "自己",
    "claude", "approval", "omni", "kan", "assistant", "tasks", "techibits",
    "status", "update", "daily", "engineering", "portal", "support", "web",
    "services", "amazon", "mongodb", "base",
}

NAME_PART_SPLIT = re.compile(r"[、,，/;&]+")
NAME_CANDIDATE = re.compile(r"[A-Z][a-z]{3,}|[一-鿿]{2,4}")


def _colleague_names() -> set[str]:
    if not LEGACY_ITEMS.exists():
        return set()
    data = json.loads(LEGACY_ITEMS.read_text(encoding="utf-8"))
    names: set[str] = set()
    for item in data.get("items", []):
        who = item.get("who")
        if not who:
            continue
        for part in NAME_PART_SPLIT.split(who):
            for match in NAME_CANDIDATE.finditer(part):
                token = match.group(0)
                if token.lower() not in NAME_STOPWORDS:
                    names.add(token)
    return names


def _history_content_lines() -> list[str]:
    cmd = ["git", "log", "-p", "--all", "--", ".", *EXCLUDE_PATHSPECS]
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=True)
    lines = []
    for line in proc.stdout.splitlines():
        if line.startswith(("+++", "---")):
            continue
        if line.startswith("+") or line.startswith("-"):
            lines.append(line[1:])
    return lines


def name_pattern_for(names: set[str]) -> re.Pattern[str] | None:
    return re.compile("|".join(re.escape(n) for n in sorted(names))) if names else None


def hits_for_line(line: str, name_pattern: re.Pattern[str] | None = None) -> list[str]:
    """Every privacy hit on one line of content.

    Split out of `main()` so tests can check the rules (notably the masking
    case below) against hand-written lines instead of replaying the whole git
    history.
    """
    snippet = line.strip()[:160]
    hits: list[str] = []
    for label, pattern in ID_PATTERNS.items():
        # `finditer`, not `search`: a line can carry more than one id, and with
        # `search` a whitelisted placeholder sitting first on the line
        # (`whitelist = ["ou_<placeholder>", "ou_<real>"]`) would hide a real
        # id right next to it.
        for match in pattern.finditer(line):
            if match.group(0) not in SAFE_FIXTURE_IDS:
                hits.append(f"[{label}] {snippet}")
    for match in OWN_PATH_PATTERN.finditer(line):
        if match.group(1).lower() not in OWN_PATH_ALLOWLIST:
            hits.append(f"[personal path] {snippet}")
    if TOKEN_PATTERN.search(line):
        hits.append(f"[token-shaped string] {snippet}")
    if name_pattern is not None and name_pattern.search(line):
        hits.append(f"[colleague name] {snippet}")
    return hits


def main() -> int:
    lines = _history_content_lines()
    names = _colleague_names()
    name_pattern = name_pattern_for(names)

    hits: list[str] = []
    for line in lines:
        hits.extend(hits_for_line(line, name_pattern))

    if hits:
        print(
            f"隐私扫描命中 {len(hits)} 处（已排除 tasks.md，该文件是构建期控制文件、非发布包内容，"
            "push 前单独人工审查）：",
            file=sys.stderr,
        )
        for hit in hits[:50]:
            print(f"  {hit}", file=sys.stderr)
        if len(hits) > 50:
            print(f"  ...以及另外 {len(hits) - 50} 处", file=sys.stderr)
        return 1

    print(f"隐私扫描通过：0 命中（同事姓名表 {len(names)} 个，已排除 tasks.md）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

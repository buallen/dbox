"""`tools/scan_private.py`: the pre-publish privacy gate.

The gate itself reads the entire git history, which is too slow (and too
dependent on Kan's live `items.json`) to run as a unit test. What's pinned here
is the part that keeps breaking instead: every fake Lark id a new test or doc
page introduces has to be registered in `SAFE_FIXTURE_IDS`, or the gate starts
failing *permanently* — the scan reads history, so a placeholder can't be
un-committed by editing the file afterwards. Catching it here means a stray
placeholder fails the task that added it, not the final audit three tasks later.
"""
from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location("dbox_scan_private_tool", ROOT / "tools" / "scan_private.py")
scan = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(scan)

SKIP_FILES = {"tasks.md"}  # build-time control file, excluded by the scan too


def _tracked_text_files() -> list[Path]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True)
    paths = []
    for name in out.stdout.split("\0"):
        if not name or name in SKIP_FILES:
            continue
        path = ROOT / name
        if path.is_file() and path.suffix.lower() not in {".png", ".gif", ".jpg", ".ttc", ".ttf"}:
            paths.append(path)
    return paths


def test_every_lark_id_in_the_tree_is_a_registered_placeholder() -> None:
    """A new fake id anywhere in the tracked tree must be in SAFE_FIXTURE_IDS."""
    unregistered: list[str] = []
    for path in _tracked_text_files():
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for label, pattern in scan.ID_PATTERNS.items():
                for match in pattern.finditer(line):
                    if match.group(0) not in scan.SAFE_FIXTURE_IDS:
                        rel = path.relative_to(ROOT)
                        unregistered.append(f"{rel}:{lineno} [{label}] {match.group(0)}")
    assert unregistered == [], (
        "未登记的 Lark id 占位串，请加入 tools/scan_private.py 的 SAFE_FIXTURE_IDS："
        + "\n".join(unregistered)
    )


def test_a_whitelisted_placeholder_does_not_mask_a_real_id_on_the_same_line() -> None:
    """The bug this guards: `search()` stopped at the first match, so a known
    placeholder listed before a real id hid it from the scan entirely."""
    placeholder = sorted(i for i in scan.SAFE_FIXTURE_IDS if i.startswith("ou_"))[0]
    # Built at runtime on purpose: a literal unregistered id in this file would
    # itself be committed to history and fail the very gate under test.
    unregistered = "ou_" + "abcdef1234567890"

    assert scan.hits_for_line(f'whitelist = ["{placeholder}"]') == []

    hits = scan.hits_for_line(f'whitelist = ["{placeholder}", "{unregistered}"]')
    assert len(hits) == 1 and "ou_" in hits[0]


def test_personal_paths_and_token_shapes_are_still_caught() -> None:
    assert scan.hits_for_line("cd /Users/" + "someone/bin") != []
    assert scan.hits_for_line("cd ~/bin") == []
    assert scan.hits_for_line("token = 'aB3' + 'x' * 40") == []
    assert scan.hits_for_line("token = " + "a1B2c3D4" * 5) != []


def test_colleague_names_are_matched_when_a_name_list_exists() -> None:
    pattern = scan.name_pattern_for({"Nonsuch"})
    assert scan.hits_for_line("reviewed by Nonsuch", pattern) != []
    assert scan.hits_for_line("reviewed by Alice", pattern) == []
    assert scan.name_pattern_for(set()) is None

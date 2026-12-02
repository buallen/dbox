import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "migrate_legacy.py"


def _write_legacy(src: Path, items: list[dict]) -> None:
    src.mkdir(parents=True, exist_ok=True)
    (src / "items.json").write_text(
        json.dumps({"version": 1, "items": items, "last_refresh": None}, ensure_ascii=False), encoding="utf-8"
    )


def test_dry_run_reports_count_and_writes_nothing(tmp_path: Path) -> None:
    src, dst = tmp_path / "src", tmp_path / "dst"
    _write_legacy(src, [{"id": "D01", "title": "a", "watch": []}, {"id": "D02", "title": "b", "watch": []}])

    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--from", str(src), "--to", str(dst), "--dry-run"],
        capture_output=True, text=True,
    )
    assert result.returncode == 0
    assert "2 项" in result.stdout
    assert not (dst / "items.json").exists()


def test_bad_watch_entries_dropped_and_counted_to_stderr(tmp_path: Path) -> None:
    """见 D209 事故：watch 数组混入缺 type 的记录，迁移脚本跳过并在 stderr 报告条数。"""
    src, dst = tmp_path / "src", tmp_path / "dst"
    _write_legacy(src, [{
        "id": "D01", "title": "混入坏记录",
        "watch": [{"no_type": "oops"}, {"type": "jira", "key": "CB-1"}, {"also_bad": 1}],
    }])

    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--from", str(src), "--to", str(dst), "--dry-run"],
        capture_output=True, text=True,
    )
    assert result.returncode == 0
    assert "跳过 2 条" in result.stderr
    assert "1 项" in result.stdout  # the item itself is kept, only its bad watch entries are dropped


def test_real_run_writes_items_json(tmp_path: Path) -> None:
    src, dst = tmp_path / "src", tmp_path / "dst"
    _write_legacy(src, [{"id": "D01", "title": "a", "watch": []}])

    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--from", str(src), "--to", str(dst)],
        capture_output=True, text=True,
    )
    assert result.returncode == 0
    written = json.loads((dst / "items.json").read_text(encoding="utf-8"))
    assert len(written["items"]) == 1


def test_existing_destination_requires_force(tmp_path: Path) -> None:
    src, dst = tmp_path / "src", tmp_path / "dst"
    _write_legacy(src, [{"id": "D01", "title": "a", "watch": []}])
    dst.mkdir()
    (dst / "items.json").write_text("{}", encoding="utf-8")

    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--from", str(src), "--to", str(dst)],
        capture_output=True, text=True,
    )
    assert result.returncode == 1
    assert "--force" in result.stderr

    result2 = subprocess.run(
        [sys.executable, str(SCRIPT), "--from", str(src), "--to", str(dst), "--force"],
        capture_output=True, text=True,
    )
    assert result2.returncode == 0

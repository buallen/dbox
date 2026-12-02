from pathlib import Path

import pytest

from dbox.store import Store


def test_load_missing_file_returns_empty_shell(tmp_path: Path) -> None:
    store = Store(tmp_path)
    data = store.load()
    assert data["items"] == []
    assert data["version"] == 1


def test_save_then_load_round_trip(tmp_path: Path) -> None:
    data = {"version": 1, "items": [{"id": "D01", "title": "测试"}], "last_refresh": None}
    Store(tmp_path).save(data)

    loaded = Store(tmp_path).load()
    assert loaded == data


def test_save_is_atomic_no_tmp_file_left(tmp_path: Path) -> None:
    Store(tmp_path).save({"version": 1, "items": [], "last_refresh": None})
    assert (tmp_path / "items.json").exists()
    assert not (tmp_path / "items.json.tmp").exists()


def test_load_caches_until_mtime_changes(tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.save({"version": 1, "items": [], "last_refresh": None})

    first = store.load()
    second = store.load()
    assert first is second  # hot read: no re-parse while mtime is unchanged

    store.save({"version": 1, "items": [{"id": "D01", "title": "x"}], "last_refresh": None})
    third = store.load()
    assert len(third["items"]) == 1
    assert third is not first


def test_load_force_bypasses_cache(tmp_path: Path) -> None:
    store = Store(tmp_path)
    store.save({"version": 1, "items": [], "last_refresh": None})
    store.load()

    # mutate the file without touching this Store's cache state via a second handle
    other = Store(tmp_path)
    other.save({"version": 1, "items": [{"id": "D01", "title": "y"}], "last_refresh": None})

    forced = store.load(force=True)
    assert len(forced["items"]) == 1


def test_locked_blocks_concurrent_writer(tmp_path: Path) -> None:
    store = Store(tmp_path)
    with store.locked():
        with pytest.raises(TimeoutError):
            with store.locked(timeout=0.1):
                pass  # pragma: no cover - should never run, lock is held above


def test_locked_released_after_with_block(tmp_path: Path) -> None:
    store = Store(tmp_path)
    with store.locked():
        pass
    with store.locked(timeout=0.5):
        pass  # lock must be free again now

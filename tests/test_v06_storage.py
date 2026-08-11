from __future__ import annotations

import json
from pathlib import Path

import pytest

from blackforge.storage import (
    StorageError,
    atomic_write_json_durable,
    ensure_directory_durable,
    workspace_lock,
)


def test_atomic_write_json_durable_replaces_complete_document(tmp_path: Path):
    target = tmp_path / "nested" / "value.json"

    atomic_write_json_durable(target, {"version": 1})
    atomic_write_json_durable(target, {"version": 2, "complete": True})

    assert json.loads(target.read_text(encoding="utf-8")) == {
        "version": 2,
        "complete": True,
    }
    assert list(target.parent.glob(f".{target.name}.*.tmp")) == []


def test_ensure_directory_durable_creates_each_component(tmp_path: Path):
    target = tmp_path / "workspace" / ".blackforge" / "artifacts"

    ensure_directory_durable(target)

    assert target.is_dir()


def test_workspace_lock_keeps_one_stable_regular_file(tmp_path: Path):
    root = tmp_path / "workspace"

    with workspace_lock(root) as first:
        inode = first.stat().st_ino

    owner = json.loads(first.read_text(encoding="utf-8"))
    assert owner["pid"] > 0

    with workspace_lock(root) as second:
        assert second == first
        assert second.stat().st_ino == inode

    assert first.is_file()


def test_workspace_lock_rejects_symlink(tmp_path: Path):
    root = tmp_path / "workspace"
    lock_dir = root / ".blackforge"
    lock_dir.mkdir(parents=True)
    target = tmp_path / "outside.lock"
    target.write_text("outside", encoding="utf-8")
    lock_path = lock_dir / "workspace.lock"
    try:
        lock_path.symlink_to(target)
    except OSError:
        pytest.skip("symlinks are unavailable in this test environment")

    with pytest.raises(StorageError, match="symlink|regular"), workspace_lock(root):
        pass

    assert target.read_text(encoding="utf-8") == "outside"

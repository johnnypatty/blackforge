import json
import os
import subprocess
import sys

import pytest

from blackforge import app_state as state
from blackforge.app_launcher import AppStateError

FIRST = "a" * 32
SECOND = "b" * 32


def app_paths(tmp_path):
    data = tmp_path / "user data"
    return state.AppPaths(
        data / "blackforge", tmp_path / "bin/blackforge", data, tmp_path / "config"
    )


def make_selection(paths, selection=FIRST, predecessor=None, *, select=True):
    legacy = selection == "legacy-v1"
    root = paths.root
    folder = root if legacy else root / "generations" / selection
    interpreter = folder / "venv/bin/python"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_bytes(b"old")
    interpreter.chmod(0o755)
    (folder / "venv/pyvenv.cfg").write_text("home = /usr/bin\n")
    (root / ".blackforge-install").write_text("blackforge-user-install-v2\n")
    receipt = {
        "schema_version": 1,
        "selection": selection,
        "version": "0.6.0",
        "predecessor": predecessor,
        "verification": "legacy-observed" if legacy else "local-wheel-sha256",
        "artifact_sha256": None if legacy else "1" * 64,
        "integrations": [],
    }
    (folder / ("legacy-receipt.json" if legacy else "receipt.json")).write_text(
        json.dumps(receipt)
    )
    if select:
        (root / "current.json").write_text(
            json.dumps({"schema_version": 1, "selection": selection})
        )
    return interpreter


@pytest.mark.parametrize("selection", [FIRST, "legacy-v1"])
def test_inspect_validates_selection_without_writing(tmp_path, selection):
    paths = app_paths(tmp_path)
    interpreter = make_selection(paths, selection)
    before = list(tmp_path.rglob("*"))
    assert state.selected_interpreter(paths.root) == interpreter
    assert state.inspect_selection(paths.root)["selection"] == selection
    assert before == list(tmp_path.rglob("*"))


@pytest.mark.parametrize(
    "value",
    [
        "{",
        "[]",
        '{"schema_version":1,"selection":"../escape"}',
        '{"schema_version":1,"selection":"legacy-v1","extra":0}',
        '{"schema_version":1,"selection":"bad","selection":"legacy-v1"}',
        '{"schema_version":true,"selection":"legacy-v1"}',
    ],
)
def test_invalid_pointer_never_repaired(tmp_path, value):
    paths = app_paths(tmp_path)
    make_selection(paths, "legacy-v1")
    pointer = paths.root / "current.json"
    pointer.write_text(value)
    with pytest.raises(AppStateError):
        state.inspect_selection(paths.root)
    assert pointer.read_text() == value


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("selection", SECOND),
        ("predecessor", FIRST),
        ("predecessor", ".."),
        ("predecessor", {}),
        ("verification", "bogus"),
        ("verification", []),
        ("artifact_sha256", "x" * 64),
        ("version", 13),
        ("version", "0.1"),
        ("integrations", {}),
        ("integrations", [{}]),
        ("integrations", [{"path": "foo", "kind": "bash", "digest": "0" * 64}]),
        ("schema_version", 2),
        ("unrecognized", False),
    ],
)
def test_invalid_receipt_cannot_activate(tmp_path, field, value):
    paths = app_paths(tmp_path)
    make_selection(paths)
    file = paths.root / "generations" / FIRST / "receipt.json"
    file.write_text(json.dumps({**json.loads(file.read_text()), field: value}))
    with pytest.raises(AppStateError):
        state.selected_interpreter(paths.root)


@pytest.mark.parametrize("part", ["receipt.json", "venv/bin/python", "venv/pyvenv.cfg"])
def test_incomplete_generation_cannot_activate(tmp_path, part):
    paths = app_paths(tmp_path)
    make_selection(paths)
    (paths.root / "generations" / FIRST / part).unlink()
    with pytest.raises(AppStateError):
        state.selected_interpreter(paths.root)


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink and mode safety")
@pytest.mark.parametrize(
    "part",
    [
        ".",
        "generations",
        f"generations/{FIRST}",
        f"generations/{FIRST}/receipt.json",
        f"generations/{FIRST}/venv/bin/python",
        "current.json",
    ],
)
def test_unsafe_permissions_and_symlinks_refused(tmp_path, part):
    paths = app_paths(tmp_path)
    make_selection(paths)
    destination = paths.root / part
    destination.chmod(0o777)
    with pytest.raises(AppStateError):
        state.selected_interpreter(paths.root)
    destination.chmod(0o700)
    destination.rename(tmp_path / "outside")
    destination.symlink_to(tmp_path / "outside")
    with pytest.raises(AppStateError):
        state.selected_interpreter(paths.root)


def test_lifecycle_lock_is_exclusive_and_reusable(tmp_path):
    paths = app_paths(tmp_path)
    lock = paths.data_home / ".blackforge-app.lock"
    with pytest.raises(ValueError), state.app_lifecycle_lock(paths):
        inode = lock.stat().st_ino
        with (
            pytest.raises(AppStateError, match="busy"),
            state.app_lifecycle_lock(paths),
        ):
            pytest.fail("recursive lock")
        probe = subprocess.run(
            [
                sys.executable,
                "-c",
                "from pathlib import Path; from blackforge.app_state import *; "
                f"app_lifecycle_lock({paths!r}).__enter__()".replace(
                    "WindowsPath(", "Path("
                ).replace("PosixPath(", "Path("),
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        assert probe.returncode and "busy" in probe.stderr
        raise ValueError
    with state.app_lifecycle_lock(paths):
        assert lock.stat().st_ino == inode
    assert not paths.root.exists()


@pytest.mark.parametrize("kind", ["file", "dir", "symlink"])
def test_foreign_lock_preserved(tmp_path, kind):
    paths = app_paths(tmp_path)
    paths.data_home.mkdir()
    lock = paths.data_home / ".blackforge-app.lock"
    if kind == "file":
        lock.write_text("foreign")
    elif kind == "dir":
        lock.mkdir()
    else:
        if os.name != "posix":
            pytest.skip("POSIX symlink")
        lock.symlink_to(tmp_path / "absent")
    with pytest.raises(AppStateError), state.app_lifecycle_lock(paths):
        pytest.fail("foreign lock")
    if kind == "file":
        assert lock.read_text() == "foreign"


@pytest.mark.parametrize("after", [False, True])
def test_activation_failure_keeps_complete_selection(tmp_path, monkeypatch, after):
    paths = app_paths(tmp_path)
    first = make_selection(paths)
    second = make_selection(paths, SECOND, FIRST, select=False)
    write = state.atomic_write_json_durable

    def fail(path, data):
        if after:
            write(path, data)
        raise OSError("fsync")

    monkeypatch.setattr(state, "atomic_write_json_durable", fail)
    with pytest.raises(AppStateError, match="uncertain" if after else "unchanged"):
        state.select_completed(paths.root, SECOND)
    assert state.selected_interpreter(paths.root) == (second if after else first)
    assert first.read_bytes() == second.read_bytes() == b"old"


def test_completed_receipt_is_immutable(tmp_path):
    paths = app_paths(tmp_path)
    make_selection(paths)
    receipt = state.inspect_selection(paths.root)
    with pytest.raises(AppStateError, match="overwrite"):
        state.write_receipt(paths.root, {**receipt, "version": "0.7.0"})
    assert state.inspect_selection(paths.root) == receipt


def test_failed_initial_activation_leaves_no_pointer(tmp_path, monkeypatch):
    paths = app_paths(tmp_path)
    make_selection(paths, select=False)

    def fail(*args):
        raise OSError("read-only volume")

    monkeypatch.setattr(state, "atomic_write_json_durable", fail)
    with pytest.raises(AppStateError, match="unchanged"):
        state.select_completed(paths.root, FIRST)
    assert not (paths.root / "current.json").exists()


def test_reject_relative_or_unsafe_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", "relative")
    with pytest.raises(AppStateError):
        state.user_app_paths()
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "bad" / "../escape"))
    with pytest.raises(AppStateError):
        state.user_app_paths()

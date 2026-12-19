import hashlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_app_state import FIRST, SECOND, app_paths, make_selection

from blackforge import app_generations as gen
from blackforge import app_state as state
from blackforge.app_launcher import AppStateError


def wheel(tmp_path):
    path = tmp_path / "blackforge_cli-0.7.0-py3-none-any.whl"
    path.write_bytes(b"wheel")
    return path


def staged(paths, path, **options):
    return gen.install_generation(
        paths,
        path,
        version="0.7.0",
        verification="local-wheel-sha256",
        artifact_sha256=hashlib.sha256(b"wheel").hexdigest(),
        **options,
    )


def fake_run(fault=None):
    def run(args, **kwargs):
        assert kwargs["timeout"] > 0
        if "venv" in args:
            assert "--copies" in args
            target = Path(args[-1])
            (target / "bin").mkdir(parents=True)
            python = target / "bin/python"
            python.write_bytes(b"new")
            python.chmod(0o755)
            (target / "pyvenv.cfg").write_text("home = /usr/bin\n")
            step = "venv"
        elif "pip" in args:
            assert "--no-index" in args and "--no-deps" in args
            assert Path(args[0]).read_bytes() == b"new"
            step = "pip"
        elif "-c" in args:
            step = "version"
        elif "--help" in args:
            step = "help"
        else:
            assert "names" in args
            step = "names"
        if fault == "timeout":
            raise subprocess.TimeoutExpired(args, 30)
        return SimpleNamespace(
            returncode=1 if step == fault else 0,
            stdout=("0.6.1" if fault == "mismatch" else
                    "0.6.0" if step == "version" and Path(args[0]).read_bytes() == b"old"
                    else "0.7.0"),
        )

    return run


@pytest.mark.parametrize(
    "fault",
    [
        "venv",
        "pip",
        "version",
        "help",
        "names",
        "timeout",
        "mismatch",
        "receipt",
        "pointer",
        "sync",
        "digest",
    ],
)
def test_failed_staging_keeps_old_selection(tmp_path, monkeypatch, fault):
    paths = app_paths(tmp_path)
    old = make_selection(paths)
    file = wheel(tmp_path)
    original = (paths.root / "current.json").read_bytes()
    monkeypatch.setattr(gen.subprocess, "run", fake_run(fault))

    def fail(*args):
        raise OSError("fault injected")

    if fault == "receipt":
        monkeypatch.setattr(gen, "write_receipt", fail)
    if fault == "pointer":
        monkeypatch.setattr(gen, "select_completed", fail)
    if fault == "sync":
        monkeypatch.setattr(gen, "fsync_directory_durable", fail)
    if fault == "digest":
        file.write_bytes(b"changed")
    with pytest.raises(AppStateError):
        staged(paths, file)
    assert (paths.root / "current.json").read_bytes() == original
    assert old == state.selected_interpreter(paths.root)
    assert old.read_bytes() == b"old"


@pytest.mark.parametrize("failure", ["help", "mismatch"])
def test_broken_rollback_target_keeps_active_version(tmp_path, monkeypatch, failure):
    paths = app_paths(tmp_path)
    make_selection(paths)
    make_selection(paths, SECOND, FIRST)
    monkeypatch.setattr(gen.subprocess, "run", fake_run(failure))
    with pytest.raises(AppStateError):
        gen.rollback_app(paths)
    assert state.inspect_selection(paths.root)["selection"] == SECOND


def test_activate_then_preview_and_rollback(tmp_path, monkeypatch):
    paths = app_paths(tmp_path)
    old = make_selection(paths)
    monkeypatch.setattr(gen.subprocess, "run", fake_run())
    receipt = staged(paths, wheel(tmp_path))
    assert state.inspect_selection(paths.root) == receipt
    assert receipt["predecessor"] == FIRST
    new = state.selected_interpreter(paths.root)
    assert new.read_bytes() == b"new"
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    preview = gen.rollback_preview(paths)
    assert preview == {
        "operation": "rollback",
        "from_version": "0.7.0",
        "to_version": "0.6.0",
        "from_selection": receipt["selection"],
        "to_selection": FIRST,
    }
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    with state.app_lifecycle_lock(paths), pytest.raises(AppStateError, match="busy"):
        gen.rollback_app(paths)
    with pytest.raises(AppStateError, match="changed"):
        gen.rollback_app(paths, expected={})
    assert gen.rollback_app(paths, expected=preview) == preview
    assert state.selected_interpreter(paths.root) == old
    assert new.read_bytes() == b"new"
    with pytest.raises(AppStateError, match="previous"):
        gen.rollback_app(paths)


@pytest.mark.parametrize("prior", [None, FIRST])
def test_no_rollback_to_missing_generation(tmp_path, prior):
    paths = app_paths(tmp_path)
    make_selection(paths, SECOND, prior)
    with pytest.raises(AppStateError):
        gen.rollback_preview(paths)
    assert not (paths.data_home / ".blackforge-app.lock").exists()


def test_rollback_rejects_cycle(tmp_path):
    paths = app_paths(tmp_path)
    make_selection(paths, FIRST, SECOND)
    make_selection(paths, SECOND, FIRST)
    with pytest.raises(AppStateError):
        gen.rollback_app(paths)
    assert json.loads((paths.root / "current.json").read_text())["selection"] == SECOND

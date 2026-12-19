import json
import os
import sys
import zipfile
from pathlib import Path

import pytest
from test_app_generations import fake_run
from test_app_state import FIRST, app_paths, make_selection

from blackforge import app_generations as gen
from blackforge import app_install as installer
from blackforge import app_state as state
from blackforge.app_launcher import V1, AppStateError
from blackforge.self_update import ReleaseInfo, SelfUpdateError, apply_release

SOURCE = Path(__file__).resolve().parents[1]


def stage(tmp_path, *, name="blackforge-cli", version="0.7.0"):
    path = tmp_path / "blackforge_cli-0.7.0-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "blackforge_cli-0.7.0.dist-info/METADATA",
            f"Name: {name}\nVersion: {version}\n\n",
        )
    return path


@pytest.mark.parametrize(
    "name, version", [("other", "0.7.0"), ("blackforge-cli", "2.0.0")]
)
def test_local_wheel_identity_checked(tmp_path, name, version):
    with pytest.raises(AppStateError):
        installer.wheel_version(stage(tmp_path, name=name, version=version))


@pytest.mark.parametrize("part", ["root", "launcher", "bash", "zsh", "fish", "man"])
def test_foreign_destinations_never_replaced(tmp_path, part):
    paths = app_paths(tmp_path)
    target = paths.root if part == "root" else installer.destinations(paths)[part]
    target.parent.mkdir(parents=True)
    target.write_bytes(b"foreign")
    with pytest.raises(AppStateError):
        installer.install(paths, SOURCE, stage(tmp_path))
    assert target.read_bytes() == b"foreign"
    assert not (paths.root / "current.json").exists()


@pytest.mark.parametrize("mode", ["missing", "native", "legacy"])
def test_non_user_installs_and_legacy_refused_before_download(
    tmp_path, monkeypatch, mode
):
    paths = app_paths(tmp_path)
    if mode != "missing":
        make_selection(paths)
    if mode == "legacy":
        (paths.root / ".blackforge-install").write_text(V1)
    monkeypatch.setattr("blackforge.self_update.user_app_paths", lambda: paths)
    monkeypatch.setattr(
        "blackforge.self_update._request_bytes",
        lambda *a, **kw: pytest.fail("download"),
    )
    with pytest.raises(SelfUpdateError, match="install.sh|pacman"):
        apply_release(ReleaseInfo("999.0.0", "", "", ()))


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink")
def test_install_reinstall_rollback_then_preserve_user_changes(
    tmp_path, monkeypatch, capsys
):
    paths = app_paths(tmp_path)
    monkeypatch.setattr(gen.subprocess, "run", fake_run())
    wheel = stage(tmp_path)
    first = installer.install(paths, SOURCE, wheel)
    assert first["verification"] == "local-wheel-sha256"
    assert paths.launcher.readlink() == paths.root / "launcher.py"
    assert len(first["integrations"]) == 5
    with monkeypatch.context() as patch:
        python = state.selected_interpreter(paths.root)
        patch.setattr(sys, "prefix", str(python.parent.parent))
        patch.setattr(sys, "executable", str(python))
        state.require_running_app(paths)
    second = installer.install(paths, SOURCE, wheel)
    assert second["predecessor"] == first["selection"]
    gen.rollback_app(paths)
    fish = paths.config_home / "fish/completions/blackforge.fish"
    fish.write_bytes(b"user")
    with pytest.raises(AppStateError, match="modified"):
        installer.install(paths, SOURCE, wheel)
    installer.uninstall(paths, SOURCE)
    assert fish.read_bytes() == b"user"
    assert str(fish) in capsys.readouterr().out
    assert not paths.launcher.is_symlink()
    assert not paths.root.exists()
    assert (paths.data_home / ".blackforge-app.lock").exists()


def test_retry_after_first_staging_failure(tmp_path, monkeypatch):
    paths = app_paths(tmp_path)
    wheel = stage(tmp_path)
    monkeypatch.setattr(gen.subprocess, "run", fake_run("pip"))
    with pytest.raises(AppStateError, match="Selection unchanged"):
        installer.install(paths, SOURCE, wheel)
    monkeypatch.setattr(gen.subprocess, "run", fake_run())
    monkeypatch.setattr(installer, "_link", lambda paths: None)
    assert installer.install(paths, SOURCE, wheel)["predecessor"] is None


def test_stock_manual_can_migrate_but_edits_are_protected(tmp_path):
    paths = app_paths(tmp_path)
    man = installer.destinations(paths)["man"]
    man.parent.mkdir(parents=True)
    man.write_bytes((SOURCE / "docs/blackforge.1").read_bytes().replace(
        b'December 2026" "BlackForge 0.7.0', b'August 2026" "BlackForge 0.6.0'
    ).replace(b"\r\n", b"\n"))
    new = {"man": b"new manual"}
    known = installer._known_files(paths, [])
    installer._preflight(paths, new, known, legacy=True)
    man.write_bytes(b"personal manual")
    with pytest.raises(AppStateError):
        installer._preflight(paths, new, known, legacy=True)


def test_arbitrary_inventory_entry_cannot_authorize_uninstall(tmp_path):
    paths = app_paths(tmp_path)
    make_selection(paths)
    file = paths.root / "generations" / FIRST / "receipt.json"
    unrelated = tmp_path / "other"
    unrelated.write_bytes(b"other")
    record = {
        "kind": "bash",
        "path": str(unrelated),
        "digest": installer.digest(b"other"),
    }
    file.write_text(
        json.dumps({**json.loads(file.read_text()), "integrations": [record]})
    )
    with pytest.raises(AppStateError):
        installer.uninstall(paths, SOURCE)
    assert unrelated.read_bytes() == b"other"
    assert paths.root.exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink")
def test_migration_resumes_from_legacy_pointer_and_retains_venv(tmp_path, monkeypatch):
    paths = app_paths(tmp_path)
    old = make_selection(paths, "legacy-v1")
    (paths.root / ".blackforge-install").write_text(V1)
    paths.launcher.parent.mkdir()
    target = old.with_name("blackforge")
    target.write_text("legacy")
    paths.launcher.symlink_to(target)
    monkeypatch.setattr(gen.subprocess, "run", fake_run())
    monkeypatch.setattr(installer, "run_step", lambda *a, **kw: "blackforge 0.6.0")
    result = installer.install(paths, SOURCE, stage(tmp_path))
    assert result["predecessor"] == "legacy-v1"
    gen.rollback_app(paths)
    assert state.selected_interpreter(paths.root) == old
    assert old.read_bytes() == b"old"
    installer.uninstall(paths, SOURCE)
    assert not paths.root.exists()

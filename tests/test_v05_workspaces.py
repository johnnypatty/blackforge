from __future__ import annotations

import json
from pathlib import Path

import pytest

from blackforge import cli
from blackforge.commands import workspace as workspace_commands
from blackforge.lockfiles import LockfileError
from blackforge.planner import plan_install
from blackforge.workspaces import (
    WorkspaceError,
    create_workspace,
    read_workspace,
    workspace_artifact_path,
    workspace_targets,
)


def test_workspace_create_merges_preset_and_explicit_packages(tmp_path: Path) -> None:
    root = tmp_path / "lab"
    manifest = create_workspace(
        root,
        ["arch:extra/nmap"],
        preset_id="network-observation",
    )
    assert manifest.schema_version == 2
    assert manifest.preset == {"id": "network-observation", "version": "1.0.0"}
    assert manifest.packages == tuple(sorted(set(manifest.packages)))
    assert "arch:extra/nmap" in manifest.packages
    assert read_workspace(root) == manifest


def test_workspace_refuses_overwrite_without_force(tmp_path: Path) -> None:
    root = tmp_path / "lab"
    create_workspace(root, ["blackarch:amass"])
    with pytest.raises(WorkspaceError, match="already exists"):
        create_workspace(root, ["blackarch:whatweb"])
    replaced = create_workspace(root, ["blackarch:whatweb"], force=True)
    assert replaced.packages == ("blackarch:whatweb",)


def test_workspace_rejects_artifact_escape(tmp_path: Path) -> None:
    root = tmp_path / "lab"
    root.mkdir()
    (root / "blackforge.workspace.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "name": "lab",
                "packages": ["blackarch:amass"],
                "preset": None,
                "snapshot_policy": "off",
                "lockfile": "../lock.json",
                "sbom": "blackforge.sbom.cdx.json",
                "generator": "blackforge/0.5.0",
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(WorkspaceError, match="inside the workspace"):
        read_workspace(root)


def test_workspace_targets_preserve_source_identity(tmp_path: Path) -> None:
    manifest = create_workspace(
        tmp_path / "lab",
        ["blackarch:amass", "arch:extra/nmap"],
    )
    assert workspace_targets(manifest) == ("extra/nmap", "blackarch/amass")
    assert workspace_artifact_path(tmp_path / "lab", "blackforge.lock.json") == (
        tmp_path / "lab" / "blackforge.lock.json"
    ).resolve()


def test_workspace_cli_create_and_show_json(tmp_path: Path, capsys) -> None:
    root = tmp_path / "lab"
    assert cli.run(["workspace", "create", str(root), "arch:extra/nmap"]) == 0
    assert (root / "blackforge.workspace.json").exists()
    capsys.readouterr()
    assert cli.run(["--json", "workspace", "show", str(root)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["packages"] == ["arch:extra/nmap"]


def test_workspace_create_dry_run_validates_and_merges_preset(
    tmp_path: Path, capsys
) -> None:
    root = tmp_path / "lab"
    assert (
        cli.run(
            [
                "--json",
                "--dry-run",
                "workspace",
                "create",
                str(root),
                "arch:extra/nmap",
                "--preset",
                "network-observation",
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["saved"] is False
    assert payload["preset"] == {"id": "network-observation", "version": "1.0.0"}
    assert "blackarch:amass" in payload["packages"]
    assert "arch:extra/nmap" in payload["packages"]
    assert not root.exists()


def test_workspace_plan_never_installs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
) -> None:
    root = tmp_path / "lab"
    create_workspace(root, ["arch:extra/nmap"])
    monkeypatch.setattr(cli.PacmanBackend, "supported", property(lambda _self: False))
    monkeypatch.setattr(
        cli.PacmanBackend,
        "install",
        lambda *_args, **_kwargs: pytest.fail("workspace plan installed packages"),
    )
    assert cli.run(["--json", "workspace", "plan", str(root)]) == 0
    assert json.loads(capsys.readouterr().out)["operation"] == "install"


def test_workspace_apply_writes_lock_and_sbom_after_success(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "lab"
    create_workspace(root, ["arch:extra/nmap"])
    monkeypatch.setattr(cli.PacmanBackend, "supported", property(lambda _self: True))
    monkeypatch.setattr(cli.PacmanBackend, "repo_enabled", property(lambda _self: True))
    monkeypatch.setattr(
        cli.PacmanBackend,
        "installed_packages",
        lambda _self: {"nmap": "7.97-1"},
    )
    monkeypatch.setattr(
        workspace_commands,
        "plan_install",
        lambda names, **_kwargs: plan_install(names),
    )
    monkeypatch.setattr(workspace_commands, "_recorded_package_operation", lambda *_a, **_k: 0)
    # v0.6 applies after normal confirmation; the old --apply flag remains a no-op.
    assert cli.run(["--yes", "workspace", "apply", str(root)]) == 0
    assert (root / "blackforge.lock.json").exists()
    assert json.loads((root / "blackforge.sbom.cdx.json").read_text())["bomFormat"] == (
        "CycloneDX"
    )


def test_workspace_apply_json_emits_one_machine_readable_document(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
) -> None:
    root = tmp_path / "lab"
    create_workspace(root, ["arch:extra/nmap"])
    monkeypatch.setattr(cli.PacmanBackend, "supported", property(lambda _self: True))
    monkeypatch.setattr(cli.PacmanBackend, "repo_enabled", property(lambda _self: True))
    monkeypatch.setattr(
        cli.PacmanBackend,
        "installed_packages",
        lambda _self: {"nmap": "7.97-1"},
    )
    monkeypatch.setattr(
        workspace_commands,
        "plan_install",
        lambda names, **_kwargs: plan_install(names),
    )
    monkeypatch.setattr(workspace_commands, "_recorded_package_operation", lambda *_a, **_k: 0)
    assert (
        cli.run(["--json", "--yes", "workspace", "apply", str(root), "--apply"])
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["operation"] == "workspace-apply"
    assert payload["plan"]["operation"] == "install"


def test_workspace_failed_apply_preserves_previous_artifacts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "lab"
    create_workspace(root, ["arch:extra/nmap"])
    lock = root / "blackforge.lock.json"
    lock.write_text('{"old": true}\n', encoding="utf-8")
    monkeypatch.setattr(cli.PacmanBackend, "supported", property(lambda _self: True))
    monkeypatch.setattr(cli.PacmanBackend, "repo_enabled", property(lambda _self: True))
    monkeypatch.setattr(
        workspace_commands,
        "plan_install",
        lambda names, **_kwargs: plan_install(names),
    )
    monkeypatch.setattr(workspace_commands, "_recorded_package_operation", lambda *_a, **_k: 1)
    assert cli.run(["--yes", "workspace", "apply", str(root), "--apply"]) == 1
    assert lock.read_text(encoding="utf-8") == '{"old": true}\n'


def test_workspace_metadata_failure_preserves_previous_artifacts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "lab"
    create_workspace(root, ["arch:extra/nmap"])
    lock = root / "blackforge.lock.json"
    sbom = root / "blackforge.sbom.cdx.json"
    lock.write_text('{"old_lock": true}\n', encoding="utf-8")
    sbom.write_text('{"old_sbom": true}\n', encoding="utf-8")
    monkeypatch.setattr(cli.PacmanBackend, "supported", property(lambda _self: True))
    monkeypatch.setattr(cli.PacmanBackend, "repo_enabled", property(lambda _self: True))
    monkeypatch.setattr(
        cli.PacmanBackend,
        "installed_packages",
        lambda _self: {"nmap": "7.97-1"},
    )
    monkeypatch.setattr(
        workspace_commands,
        "plan_install",
        lambda names, **_kwargs: plan_install(names),
    )
    monkeypatch.setattr(workspace_commands, "_recorded_package_operation", lambda *_a, **_k: 0)
    monkeypatch.setattr(
        workspace_commands,
        "sbom_from_lock",
        lambda *_args: (_ for _ in ()).throw(LockfileError("SBOM failed")),
    )
    with pytest.raises(LockfileError, match="SBOM failed"):
        cli.run(["--yes", "workspace", "apply", str(root), "--apply"])
    assert lock.read_text(encoding="utf-8") == '{"old_lock": true}\n'
    assert sbom.read_text(encoding="utf-8") == '{"old_sbom": true}\n'

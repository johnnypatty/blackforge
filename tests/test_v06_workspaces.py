from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from blackforge import cli
from blackforge import workspaces as workspace_module
from blackforge.operations import OperationOptions
from blackforge.workspaces import (
    WorkspaceApplyServices,
    WorkspaceError,
    WorkspaceManifestV1,
    WorkspaceManifestV2,
    apply_workspace,
    apply_workspace_migration,
    create_workspace,
    plan_workspace_migration,
    read_workspace,
    record_workspace_apply,
    sha256_file,
)


def _write_v1_workspace(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / "blackforge.workspace.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "name": root.name,
                "packages": ["arch:extra/nmap", "blackarch:amass"],
                "preset": None,
                "snapshot_policy": "when-available",
                "lockfile": "blackforge.lock.json",
                "sbom": "blackforge.sbom.cdx.json",
                "generator": "blackforge/0.5.0",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def test_workspace_v2_round_trip_preserves_provenance(tmp_path: Path):
    root = tmp_path / "lab"

    created = create_workspace(
        root,
        ["arch:extra/nmap", "blackarch:amass"],
        preset_ids=["network-observation"],
        snapshot_policy="required",
        include_spdx=True,
    )
    loaded = read_workspace(root)

    assert loaded == created
    assert isinstance(loaded, WorkspaceManifestV2)
    assert loaded.schema_version == 2
    assert loaded.preset_inputs[0].digest
    assert loaded.artifacts.spdx_sbom == "blackforge.sbom.spdx.json"
    assert loaded.requested_packages == tuple(sorted(loaded.requested_packages))


def test_reading_v1_never_rewrites_it(tmp_path: Path):
    path = _write_v1_workspace(tmp_path / "legacy")
    before = path.read_bytes()

    loaded = read_workspace(path.parent)

    assert isinstance(loaded, WorkspaceManifestV1)
    assert loaded.schema_version == 1
    assert path.read_bytes() == before


def test_workspace_v2_rejects_unknown_fields(tmp_path: Path):
    root = tmp_path / "invalid"
    root.mkdir()
    value = {
        "schema_version": 2,
        "name": "invalid",
        "requested_packages": ["arch:extra/nmap"],
        "preset_inputs": [],
        "environment_capture": None,
        "snapshot_policy": "off",
        "artifacts": {
            "plan_v2": "blackforge.plan.v2.json",
            "lock": "blackforge.lock.json",
            "cyclonedx_sbom": "blackforge.sbom.cdx.json",
            "spdx_sbom": None,
        },
        "last_application": None,
        "generator": "blackforge/0.6.0",
        "execute": ["curl", "https://example.test"],
    }
    (root / "blackforge.workspace.json").write_text(
        json.dumps(value), encoding="utf-8"
    )

    with pytest.raises(WorkspaceError, match="Unsupported workspace fields"):
        read_workspace(root)


def test_workspace_v2_rejects_escaping_artifact_path(tmp_path: Path):
    root = tmp_path / "escape"
    created = create_workspace(root, ["arch:extra/nmap"])
    value = created.to_dict()
    value["artifacts"]["lock"] = "../outside.json"
    (root / "blackforge.workspace.json").write_text(
        json.dumps(value), encoding="utf-8"
    )

    with pytest.raises(WorkspaceError, match="inside the workspace"):
        read_workspace(root)


def test_workspace_migration_is_previewed_and_source_hash_bound(tmp_path: Path):
    path = _write_v1_workspace(tmp_path / "legacy-migration")

    migration = plan_workspace_migration(path.parent)

    assert migration.after.snapshot_policy == "optional"
    assert migration.source_sha256 == sha256_file(path)
    assert "schema_version" in migration.changed_fields
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(WorkspaceError, match="changed after migration preview"):
        apply_workspace_migration(path.parent, migration)


def test_workspace_migration_preserves_legacy_artifact_names(tmp_path: Path):
    path = _write_v1_workspace(tmp_path / "legacy-artifacts")
    migration = plan_workspace_migration(path.parent)

    migrated = apply_workspace_migration(path.parent, migration)

    assert migrated.artifacts.plan_v2 == "blackforge.plan.v2.json"
    assert migrated.artifacts.lock == "blackforge.lock.json"
    assert migrated.artifacts.cyclonedx_sbom == "blackforge.sbom.cdx.json"
    assert migrated.artifacts.spdx_sbom is None
    assert read_workspace(path.parent) == migrated


def test_workspace_migrate_cli_previews_then_applies_explicitly(tmp_path: Path):
    path = _write_v1_workspace(tmp_path / "legacy-cli")
    before = path.read_bytes()

    assert cli.run(["--dry-run", "workspace", "migrate", str(path.parent)]) == 0
    assert path.read_bytes() == before
    assert cli.run(["--yes", "workspace", "migrate", str(path.parent)]) == 0
    assert isinstance(read_workspace(path.parent), WorkspaceManifestV2)


class _StateLock:
    @contextmanager
    def hold(self, _owner):
        yield


def test_workspace_apply_links_exact_plan_transaction_and_exports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    root = tmp_path / "linked"
    create_workspace(root, ["arch:extra/nmap"], include_spdx=True)
    plan = SimpleNamespace(
        digest="a" * 64,
        requested=("arch:extra/nmap",),
        to_dict=lambda: {
            "schema_version": 2,
            "digest": "a" * 64,
            "requested": ["arch:extra/nmap"],
        },
    )
    record = SimpleNamespace(
        phase="completed",
        plan_digest=plan.digest,
        transaction_id="transaction-1",
    )
    operation = SimpleNamespace(plan=plan, record=record, status="completed")
    monkeypatch.setattr(workspace_module, "prepare_operation", lambda *_a, **_k: plan)
    monkeypatch.setattr(
        workspace_module, "execute_operation", lambda *_a, **_k: operation
    )
    services = WorkspaceApplyServices(
        backend=object(),
        journal=object(),
        state_lock=_StateLock(),
        build_lock=lambda _result: {"schema_version": 1, "packages": []},
        build_cyclonedx=lambda _result: {
            "bomFormat": "CycloneDX",
            "components": [],
        },
        build_spdx=lambda _result, _manifest: {
            "spdxVersion": "SPDX-2.3",
            "packages": [],
        },
    )

    result = apply_workspace(
        root,
        services=services,
        options=OperationOptions(),
        confirmer=lambda _prompt: True,
    )

    loaded = read_workspace(root)
    assert isinstance(loaded, WorkspaceManifestV2)
    assert loaded.last_application is not None
    assert loaded.last_application.plan_digest == result.plan.digest
    assert loaded.last_application.transaction_id == result.record.transaction_id
    plan_payload = json.loads(
        (root / loaded.artifacts.plan_v2).read_text(encoding="utf-8")
    )
    assert plan_payload["digest"] == result.plan.digest
    assert (root / loaded.artifacts.cyclonedx_sbom).is_file()
    assert loaded.artifacts.spdx_sbom is not None
    assert (root / loaded.artifacts.spdx_sbom).is_file()


def test_applying_v1_never_rewrites_or_migrates_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    path = _write_v1_workspace(tmp_path / "legacy-apply")
    before = path.read_bytes()
    plan = SimpleNamespace(digest="b" * 64, requested=(), to_dict=dict)
    record = SimpleNamespace(
        phase="completed", plan_digest=plan.digest, transaction_id="transaction-2"
    )
    operation = SimpleNamespace(plan=plan, record=record, status="completed")
    monkeypatch.setattr(workspace_module, "prepare_operation", lambda *_a, **_k: plan)
    monkeypatch.setattr(
        workspace_module, "execute_operation", lambda *_a, **_k: operation
    )
    services = WorkspaceApplyServices(
        object(),
        object(),
        _StateLock(),
        lambda _result: {},
        lambda _result: {},
        lambda _result, _manifest: None,
    )

    apply_workspace(
        path.parent,
        services=services,
        options=OperationOptions(),
        confirmer=lambda _prompt: True,
    )

    assert path.read_bytes() == before


def test_failed_workspace_operation_cannot_stage_or_link_artifacts(tmp_path: Path):
    root = tmp_path / "failed-link"
    manifest = create_workspace(root, ["arch:extra/nmap"])
    source = root / "blackforge.workspace.json"
    plan = SimpleNamespace(
        digest="c" * 64,
        to_dict=lambda: {"schema_version": 2, "digest": "c" * 64},
    )
    operation = SimpleNamespace(
        plan=plan,
        record=SimpleNamespace(
            phase="failed",
            plan_digest=plan.digest,
            transaction_id="failed-transaction",
        ),
    )

    with pytest.raises(WorkspaceError, match="completed transaction"):
        record_workspace_apply(
            root,
            manifest,
            expected_manifest_sha256=sha256_file(source),
            operation=operation,
            lock={},
            cyclonedx={"bomFormat": "CycloneDX"},
        )

    assert not (root / ".blackforge" / "artifacts").exists()
    assert read_workspace(root).last_application is None

"""Reproducible, data-only BlackForge workspaces."""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, TypeAlias
from urllib.parse import urlsplit

from . import __version__
from .catalog import Catalog, bundled_catalog
from .community import CommunityPresetError, resolve_community_preset
from .environment import ENVIRONMENT_SCHEMA_VERSION, EnvironmentManifest
from .operations import (
    Confirmer,
    OperationOptions,
    OperationResult,
    PackageStateLock,
    execute_operation,
    prepare_operation,
)
from .sources import (
    ArchToolCatalog,
    InstallReferenceResolver,
    SourceError,
    bundled_arch_catalog,
    parse_source_qualified_reference,
)
from .storage import (
    atomic_write_json_durable,
    ensure_directory_durable,
    fsync_directory_durable,
    workspace_lock,
)
from .transactions import TransactionJournal

WORKSPACE_SCHEMA_VERSION = 2
WORKSPACE_FILENAME = "blackforge.workspace.json"
DEFAULT_PLAN_V2 = "blackforge.plan.v2.json"
DEFAULT_LOCKFILE = "blackforge.lock.json"
DEFAULT_SBOM = "blackforge.sbom.cdx.json"
DEFAULT_SPDX_SBOM = "blackforge.sbom.spdx.json"
MAX_WORKSPACE_BYTES = 128 * 1024
MAX_WORKSPACE_PACKAGES = 256
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,79}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_TRANSACTION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_V1_KEYS = {
    "schema_version",
    "name",
    "packages",
    "preset",
    "snapshot_policy",
    "lockfile",
    "sbom",
    "generator",
}
_V2_KEYS = {
    "schema_version",
    "name",
    "requested_packages",
    "preset_inputs",
    "environment_capture",
    "snapshot_policy",
    "artifacts",
    "last_application",
    "generator",
}

SnapshotPolicy: TypeAlias = Literal["off", "optional", "required"]


class WorkspaceError(RuntimeError):
    """Raised when workspace data is unsafe, invalid, or unreadable."""


def _require_exact_keys(
    value: object,
    expected: set[str],
    *,
    field: str,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise WorkspaceError(f"{field} must be an object")
    unexpected = sorted(set(value) - expected)
    missing = sorted(expected - set(value))
    if unexpected:
        raise WorkspaceError(f"Unsupported workspace fields in {field}: {unexpected}")
    if missing:
        raise WorkspaceError(f"Missing workspace fields in {field}: {missing}")
    return value


def _validate_name(name: str) -> None:
    if not _NAME.fullmatch(name):
        raise WorkspaceError("Workspace name must be 1 to 80 safe characters")


def _validate_generator(generator: str) -> None:
    if not generator.startswith("blackforge/") or len(generator) > 80:
        raise WorkspaceError("Workspace generator is invalid")


def _validate_sha256(value: str, *, field: str) -> None:
    if not _SHA256.fullmatch(value):
        raise WorkspaceError(f"{field} must be a lowercase SHA-256 digest")


def _validate_https(value: str, *, field: str) -> None:
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise WorkspaceError(f"{field} must be an HTTPS URL without credentials")


@dataclass(frozen=True, slots=True)
class ResolvedPreset:
    id: str
    version: str
    review_url: str
    digest: str
    packages: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class WorkspacePresetInput:
    id: str
    version: str
    review_url: str
    digest: str

    def __post_init__(self) -> None:
        if not self.id or len(self.id) > 80:
            raise WorkspaceError("Workspace preset ID is invalid")
        if not self.version or len(self.version) > 64:
            raise WorkspaceError("Workspace preset version is invalid")
        _validate_https(self.review_url, field="Workspace preset review URL")
        _validate_sha256(self.digest, field="Workspace preset digest")

    @classmethod
    def from_preset(cls, preset: ResolvedPreset) -> WorkspacePresetInput:
        return cls(
            id=preset.id,
            version=preset.version,
            review_url=preset.review_url,
            digest=preset.digest,
        )

    def to_dict(self) -> dict[str, str]:
        return {
            "id": self.id,
            "version": self.version,
            "review_url": self.review_url,
            "digest": self.digest,
        }

    @classmethod
    def from_dict(cls, value: object) -> WorkspacePresetInput:
        item = _require_exact_keys(
            value,
            {"id", "version", "review_url", "digest"},
            field="preset_inputs[]",
        )
        return cls(*(str(item[key]) for key in ("id", "version", "review_url", "digest")))


@dataclass(frozen=True, slots=True)
class EnvironmentCaptureProvenance:
    name: str
    schema_version: int
    created_at: str
    sha256: str

    def __post_init__(self) -> None:
        if not self.name or len(self.name) > 256:
            raise WorkspaceError("Environment capture name is invalid")
        if self.schema_version != ENVIRONMENT_SCHEMA_VERSION:
            raise WorkspaceError("Environment capture schema is unsupported")
        if not self.created_at or len(self.created_at) > 64:
            raise WorkspaceError("Environment capture timestamp is invalid")
        _validate_sha256(self.sha256, field="Environment capture digest")

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "schema_version": self.schema_version,
            "created_at": self.created_at,
            "sha256": self.sha256,
        }

    @classmethod
    def from_dict(cls, value: object) -> EnvironmentCaptureProvenance:
        item = _require_exact_keys(
            value,
            {"name", "schema_version", "created_at", "sha256"},
            field="environment_capture",
        )
        return cls(
            name=str(item["name"]),
            schema_version=int(item["schema_version"]),
            created_at=str(item["created_at"]),
            sha256=str(item["sha256"]),
        )


@dataclass(frozen=True, slots=True)
class WorkspaceArtifactPaths:
    plan_v2: str
    lock: str
    cyclonedx_sbom: str
    spdx_sbom: str | None

    def to_dict(self) -> dict[str, object]:
        return {
            "plan_v2": self.plan_v2,
            "lock": self.lock,
            "cyclonedx_sbom": self.cyclonedx_sbom,
            "spdx_sbom": self.spdx_sbom,
        }

    @classmethod
    def from_dict(cls, value: object) -> WorkspaceArtifactPaths:
        item = _require_exact_keys(
            value,
            {"plan_v2", "lock", "cyclonedx_sbom", "spdx_sbom"},
            field="artifacts",
        )
        spdx = item["spdx_sbom"]
        if spdx is not None and not isinstance(spdx, str):
            raise WorkspaceError("artifacts.spdx_sbom must be a string or null")
        return cls(
            plan_v2=str(item["plan_v2"]),
            lock=str(item["lock"]),
            cyclonedx_sbom=str(item["cyclonedx_sbom"]),
            spdx_sbom=spdx,
        )


@dataclass(frozen=True, slots=True)
class WorkspaceApplyLink:
    plan_digest: str
    transaction_id: str

    def __post_init__(self) -> None:
        _validate_sha256(self.plan_digest, field="Applied plan digest")
        if not _TRANSACTION_ID.fullmatch(self.transaction_id):
            raise WorkspaceError("Applied transaction ID is invalid")

    def to_dict(self) -> dict[str, str]:
        return {
            "plan_digest": self.plan_digest,
            "transaction_id": self.transaction_id,
        }

    @classmethod
    def from_dict(cls, value: object) -> WorkspaceApplyLink:
        item = _require_exact_keys(
            value,
            {"plan_digest", "transaction_id"},
            field="last_application",
        )
        return cls(str(item["plan_digest"]), str(item["transaction_id"]))


@dataclass(frozen=True, slots=True)
class WorkspaceManifestV1:
    schema_version: Literal[1]
    name: str
    packages: tuple[str, ...]
    preset: dict[str, str] | None
    snapshot_policy: Literal["off", "when-available"]
    lockfile: str
    sbom: str
    generator: str

    def __post_init__(self) -> None:
        if self.schema_version != 1:
            raise WorkspaceError("Unsupported workspace schema")
        _validate_name(self.name)
        _validate_package_identities(self.packages)
        if self.snapshot_policy not in {"off", "when-available"}:
            raise WorkspaceError("Snapshot policy must be off or when-available")
        if self.preset is not None and (
            set(self.preset) != {"id", "version"} or not all(self.preset.values())
        ):
            raise WorkspaceError("Workspace preset provenance is malformed")
        _validate_generator(self.generator)

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "name": self.name,
            "packages": list(self.packages),
            "preset": self.preset,
            "snapshot_policy": self.snapshot_policy,
            "lockfile": self.lockfile,
            "sbom": self.sbom,
            "generator": self.generator,
        }

    @classmethod
    def from_dict(cls, value: object) -> WorkspaceManifestV1:
        item = _require_exact_keys(value, _V1_KEYS, field="workspace")
        packages = item["packages"]
        preset = item["preset"]
        if not isinstance(packages, list) or any(not isinstance(v, str) for v in packages):
            raise WorkspaceError("Workspace packages must be a list of strings")
        if preset is not None and not isinstance(preset, dict):
            raise WorkspaceError("Workspace preset must be an object or null")
        return cls(
            schema_version=1,
            name=str(item["name"]),
            packages=tuple(packages),
            preset={str(key): str(entry) for key, entry in preset.items()}
            if preset is not None
            else None,
            snapshot_policy=str(item["snapshot_policy"]),  # type: ignore[arg-type]
            lockfile=str(item["lockfile"]),
            sbom=str(item["sbom"]),
            generator=str(item["generator"]),
        )


@dataclass(frozen=True, slots=True)
class WorkspaceManifestV2:
    schema_version: Literal[2]
    name: str
    requested_packages: tuple[str, ...]
    preset_inputs: tuple[WorkspacePresetInput, ...]
    environment_capture: EnvironmentCaptureProvenance | None
    snapshot_policy: SnapshotPolicy
    artifacts: WorkspaceArtifactPaths
    last_application: WorkspaceApplyLink | None
    generator: str

    def __post_init__(self) -> None:
        if self.schema_version != 2:
            raise WorkspaceError("Unsupported workspace schema")
        _validate_name(self.name)
        _validate_package_identities(self.requested_packages)
        if self.preset_inputs != tuple(sorted(self.preset_inputs, key=lambda item: item.id)):
            raise WorkspaceError("Workspace preset inputs must be sorted by ID")
        ids = [item.id for item in self.preset_inputs]
        if len(ids) != len(set(ids)):
            raise WorkspaceError("Workspace preset inputs contain duplicate IDs")
        if self.snapshot_policy not in {"off", "optional", "required"}:
            raise WorkspaceError("Snapshot policy must be off, optional, or required")
        _validate_generator(self.generator)

    @property
    def packages(self) -> tuple[str, ...]:
        """Compatibility view used by the v0.5 command adapters."""

        return self.requested_packages

    @property
    def preset(self) -> dict[str, str] | None:
        if len(self.preset_inputs) != 1:
            return None
        item = self.preset_inputs[0]
        return {"id": item.id, "version": item.version}

    @property
    def lockfile(self) -> str:
        return self.artifacts.lock

    @property
    def sbom(self) -> str:
        return self.artifacts.cyclonedx_sbom

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "name": self.name,
            "requested_packages": list(self.requested_packages),
            "preset_inputs": [item.to_dict() for item in self.preset_inputs],
            "environment_capture": self.environment_capture.to_dict()
            if self.environment_capture
            else None,
            "snapshot_policy": self.snapshot_policy,
            "artifacts": self.artifacts.to_dict(),
            "last_application": self.last_application.to_dict()
            if self.last_application
            else None,
            "generator": self.generator,
        }

    @classmethod
    def from_dict(cls, value: object) -> WorkspaceManifestV2:
        item = _require_exact_keys(value, _V2_KEYS, field="workspace")
        packages = item["requested_packages"]
        presets = item["preset_inputs"]
        if not isinstance(packages, list) or any(not isinstance(v, str) for v in packages):
            raise WorkspaceError("Workspace requested_packages must be a list of strings")
        if not isinstance(presets, list):
            raise WorkspaceError("Workspace preset_inputs must be a list")
        environment = item["environment_capture"]
        application = item["last_application"]
        return cls(
            schema_version=2,
            name=str(item["name"]),
            requested_packages=tuple(packages),
            preset_inputs=tuple(WorkspacePresetInput.from_dict(value) for value in presets),
            environment_capture=EnvironmentCaptureProvenance.from_dict(environment)
            if environment is not None
            else None,
            snapshot_policy=str(item["snapshot_policy"]),  # type: ignore[arg-type]
            artifacts=WorkspaceArtifactPaths.from_dict(item["artifacts"]),
            last_application=WorkspaceApplyLink.from_dict(application)
            if application is not None
            else None,
            generator=str(item["generator"]),
        )


WorkspaceManifest: TypeAlias = WorkspaceManifestV1 | WorkspaceManifestV2


@dataclass(frozen=True, slots=True)
class WorkspaceMigrationPlan:
    source_sha256: str
    before: WorkspaceManifestV1
    after: WorkspaceManifestV2
    changed_fields: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class WorkspaceApplyServices:
    backend: object
    journal: TransactionJournal | object
    state_lock: PackageStateLock | object
    build_lock: Callable[[OperationResult], Mapping[str, object]]
    build_cyclonedx: Callable[[OperationResult], Mapping[str, object]]
    build_spdx: Callable[
        [OperationResult, WorkspaceManifestV2], Mapping[str, object] | None
    ]


@dataclass(frozen=True, slots=True)
class StagedWorkspaceGeneration:
    staging_path: Path
    final_path: Path
    paths: WorkspaceArtifactPaths
    artifact_manifest_sha256: str


def _validate_package_identities(packages: Iterable[str]) -> None:
    values = tuple(packages)
    if not values or len(values) > MAX_WORKSPACE_PACKAGES:
        raise WorkspaceError(
            f"A workspace must contain 1 to {MAX_WORKSPACE_PACKAGES} packages"
        )
    if values != tuple(sorted(set(values))):
        raise WorkspaceError("Workspace packages must be sorted and unique")
    try:
        for reference in values:
            parse_source_qualified_reference(reference)
        InstallReferenceResolver(
            blackarch=bundled_catalog(),
            arch=bundled_arch_catalog(),
        ).resolve_many(values)
    except SourceError as exc:
        raise WorkspaceError(str(exc)) from exc


def workspace_manifest_path(path: Path) -> Path:
    return path.absolute() / WORKSPACE_FILENAME


def workspace_artifact_path(root: Path, relative: str) -> Path:
    candidate = Path(relative)
    if (
        not relative
        or candidate.is_absolute()
        or any(part in {"", ".", ".."} for part in candidate.parts)
    ):
        raise WorkspaceError("Workspace artifacts must stay inside the workspace")
    resolved_root = root.resolve()
    resolved = (resolved_root / candidate).resolve()
    if resolved != resolved_root and resolved_root not in resolved.parents:
        raise WorkspaceError("Workspace artifacts must stay inside the workspace")
    return resolved


def _validate_artifacts(root: Path, manifest: WorkspaceManifest) -> None:
    if isinstance(manifest, WorkspaceManifestV1):
        values: tuple[str | None, ...] = (manifest.lockfile, manifest.sbom)
    else:
        values = (
            manifest.artifacts.plan_v2,
            manifest.artifacts.lock,
            manifest.artifacts.cyclonedx_sbom,
            manifest.artifacts.spdx_sbom,
        )
    paths = [workspace_artifact_path(root, value) for value in values if value]
    if len(paths) != len(set(paths)):
        raise WorkspaceError("Workspace artifact paths must be distinct")


def resolve_reviewed_presets(preset_ids: Iterable[str]) -> tuple[ResolvedPreset, ...]:
    result: list[ResolvedPreset] = []
    for preset_id in preset_ids:
        try:
            preset = resolve_community_preset(preset_id)
        except CommunityPresetError as exc:
            raise WorkspaceError(str(exc)) from exc
        if not preset.reviewed or preset.review is None or not preset.integrity_sha256:
            raise WorkspaceError(f"Preset {preset.id!r} is not release-reviewed")
        result.append(
            ResolvedPreset(
                id=preset.id,
                version=preset.version,
                review_url=preset.review.source,
                digest=preset.integrity_sha256,
                packages=preset.packages,
            )
        )
    ids = [preset.id for preset in result]
    if len(ids) != len(set(ids)):
        raise WorkspaceError("Workspace preset inputs contain duplicate IDs")
    return tuple(sorted(result, key=lambda preset: preset.id))


def environment_install_references(
    environment: EnvironmentManifest,
    *,
    arch: ArchToolCatalog,
) -> tuple[str, ...]:
    references: list[str] = []
    for package in environment.packages:
        if package.ref.source == "blackarch":
            references.append(f"blackarch:{package.ref.name}")
            continue
        tool = arch.by_name.get(package.ref.name)
        if tool is None:
            raise WorkspaceError(
                f"Environment package arch:{package.ref.name} is not reviewed"
            )
        references.append(tool.id)
    return tuple(references)


def capture_provenance(
    environment: EnvironmentManifest | None,
    environment_sha256: str | None,
) -> EnvironmentCaptureProvenance | None:
    if environment is None:
        if environment_sha256 is not None:
            raise WorkspaceError("Environment digest was supplied without an environment")
        return None
    if environment_sha256 is None:
        payload = json.dumps(
            environment.to_dict(),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        environment_sha256 = hashlib.sha256(payload).hexdigest()
    return EnvironmentCaptureProvenance(
        name=environment.name,
        schema_version=ENVIRONMENT_SCHEMA_VERSION,
        created_at=environment.created_at,
        sha256=environment_sha256,
    )


def build_workspace_manifest(
    path: Path,
    packages: Iterable[str],
    *,
    preset_ids: Iterable[str] = (),
    preset_id: str | None = None,
    environment: EnvironmentManifest | None = None,
    environment_sha256: str | None = None,
    snapshot_policy: SnapshotPolicy = "off",
    include_spdx: bool = False,
    blackarch: Catalog | None = None,
    arch: ArchToolCatalog | None = None,
) -> WorkspaceManifestV2:
    root = path.absolute()
    selected_ids = tuple(preset_ids)
    if preset_id is not None:
        if selected_ids:
            raise WorkspaceError("Use preset_id or preset_ids, not both")
        selected_ids = (preset_id,)
    presets = resolve_reviewed_presets(selected_ids)
    requested = list(packages)
    for preset in presets:
        requested.extend(preset.packages)
    arch_catalog = arch or bundled_arch_catalog()
    if environment is not None:
        requested.extend(environment_install_references(environment, arch=arch_catalog))
    try:
        references = InstallReferenceResolver(
            blackarch=blackarch or bundled_catalog(),
            arch=arch_catalog,
        ).resolve_many(requested)
    except SourceError as exc:
        raise WorkspaceError(str(exc)) from exc
    manifest = WorkspaceManifestV2(
        schema_version=2,
        name=root.name,
        requested_packages=tuple(item.identity for item in references),
        preset_inputs=tuple(WorkspacePresetInput.from_preset(item) for item in presets),
        environment_capture=capture_provenance(environment, environment_sha256),
        snapshot_policy=snapshot_policy,
        artifacts=WorkspaceArtifactPaths(
            plan_v2=DEFAULT_PLAN_V2,
            lock=DEFAULT_LOCKFILE,
            cyclonedx_sbom=DEFAULT_SBOM,
            spdx_sbom=DEFAULT_SPDX_SBOM if include_spdx else None,
        ),
        last_application=None,
        generator=f"blackforge/{__version__}",
    )
    _validate_artifacts(root, manifest)
    return manifest


def create_workspace(
    path: Path,
    packages: Iterable[str],
    *,
    preset_ids: Iterable[str] = (),
    preset_id: str | None = None,
    environment: EnvironmentManifest | None = None,
    environment_sha256: str | None = None,
    snapshot_policy: SnapshotPolicy = "off",
    include_spdx: bool = False,
    force: bool = False,
    blackarch: Catalog | None = None,
    arch: ArchToolCatalog | None = None,
) -> WorkspaceManifestV2:
    root = path.absolute()
    if root.exists() and (not root.is_dir() or root.is_symlink()):
        raise WorkspaceError(f"Workspace root is not a safe directory: {root}")
    manifest = build_workspace_manifest(
        root,
        packages,
        preset_ids=preset_ids,
        preset_id=preset_id,
        environment=environment,
        environment_sha256=environment_sha256,
        snapshot_policy=snapshot_policy,
        include_spdx=include_spdx,
        blackarch=blackarch,
        arch=arch,
    )
    manifest_path = workspace_manifest_path(root)
    with workspace_lock(root):
        if manifest_path.exists() and not force:
            raise WorkspaceError(f"Workspace already exists: {manifest_path}")
        if manifest_path.is_symlink():
            raise WorkspaceError("Workspace manifest cannot be a symlink")
        atomic_write_json_durable(manifest_path, manifest.to_dict())
    return manifest


def read_bounded_workspace_bytes(path: Path) -> bytes:
    try:
        if path.is_symlink():
            raise WorkspaceError("Workspace manifest cannot be a symlink")
        if path.stat().st_size > MAX_WORKSPACE_BYTES:
            raise WorkspaceError(
                f"Workspace manifest exceeds {MAX_WORKSPACE_BYTES} bytes"
            )
        return path.read_bytes()
    except WorkspaceError:
        raise
    except OSError as exc:
        raise WorkspaceError(f"Unable to read workspace {path}: {exc}") from exc


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_file(path: Path) -> str:
    try:
        return sha256_bytes(path.read_bytes())
    except OSError as exc:
        raise WorkspaceError(f"Unable to hash workspace file {path}: {exc}") from exc


def parse_workspace_bytes(raw: bytes) -> WorkspaceManifest:
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WorkspaceError(f"Unable to parse workspace: {exc}") from exc
    if not isinstance(value, dict) or type(value.get("schema_version")) is not int:
        raise WorkspaceError("Workspace schema_version must be an integer")
    if value["schema_version"] == 1:
        return WorkspaceManifestV1.from_dict(value)
    if value["schema_version"] == 2:
        return WorkspaceManifestV2.from_dict(value)
    raise WorkspaceError(f"Unsupported workspace schema: {value['schema_version']!r}")


def require_v1(manifest: WorkspaceManifest) -> WorkspaceManifestV1:
    if not isinstance(manifest, WorkspaceManifestV1):
        raise WorkspaceError("Only schema-v1 workspaces require migration")
    return manifest


def migrate_v1_value(before: WorkspaceManifestV1) -> WorkspaceManifestV2:
    preset_inputs: tuple[WorkspacePresetInput, ...] = ()
    if before.preset is not None:
        preset_id = before.preset["id"]
        resolved = resolve_reviewed_presets((preset_id,))
        if not resolved or resolved[0].version != before.preset["version"]:
            raise WorkspaceError(
                f"Legacy preset provenance cannot be proven: {preset_id}"
            )
        preset_inputs = (WorkspacePresetInput.from_preset(resolved[0]),)
    return WorkspaceManifestV2(
        schema_version=2,
        name=before.name,
        requested_packages=before.packages,
        preset_inputs=preset_inputs,
        environment_capture=None,
        snapshot_policy=(
            "optional" if before.snapshot_policy == "when-available" else "off"
        ),
        artifacts=WorkspaceArtifactPaths(
            plan_v2=DEFAULT_PLAN_V2,
            lock=before.lockfile,
            cyclonedx_sbom=before.sbom,
            spdx_sbom=None,
        ),
        last_application=None,
        generator=f"blackforge/{__version__}",
    )


def workspace_changed_fields(
    before: WorkspaceManifestV1,
    after: WorkspaceManifestV2,
) -> tuple[str, ...]:
    old = before.to_dict()
    new = after.to_dict()
    return tuple(
        sorted(
            key
            for key in set(old) | set(new)
            if old.get(key) != new.get(key)
        )
    )


def validate_workspace_v2(root: Path, manifest: WorkspaceManifestV2) -> None:
    if not isinstance(manifest, WorkspaceManifestV2):
        raise WorkspaceError("A schema-v2 workspace is required")
    _validate_artifacts(root, manifest)


def plan_workspace_migration(path: Path) -> WorkspaceMigrationPlan:
    source_path = workspace_manifest_path(path)
    source_bytes = read_bounded_workspace_bytes(source_path)
    before = require_v1(parse_workspace_bytes(source_bytes))
    after = migrate_v1_value(before)
    validate_workspace_v2(path.absolute(), after)
    return WorkspaceMigrationPlan(
        source_sha256=sha256_bytes(source_bytes),
        before=before,
        after=after,
        changed_fields=workspace_changed_fields(before, after),
    )


def apply_workspace_migration(
    path: Path,
    migration: WorkspaceMigrationPlan,
) -> WorkspaceManifestV2:
    root = path.absolute()
    source_path = workspace_manifest_path(root)
    with workspace_lock(root):
        source_bytes = read_bounded_workspace_bytes(source_path)
        if sha256_bytes(source_bytes) != migration.source_sha256:
            raise WorkspaceError("Workspace changed after migration preview")
        current = require_v1(parse_workspace_bytes(source_bytes))
        if current != migration.before:
            raise WorkspaceError("Workspace changed after migration preview")
        validate_workspace_v2(root, migration.after)
        atomic_write_json_durable(source_path, migration.after.to_dict())
    return migration.after


def read_workspace(path: Path) -> WorkspaceManifest:
    root = path.absolute()
    manifest_path = workspace_manifest_path(root)
    raw = read_bounded_workspace_bytes(manifest_path)
    manifest = parse_workspace_bytes(raw)
    _validate_artifacts(root, manifest)
    return manifest


def workspace_targets(manifest: WorkspaceManifest) -> tuple[str, ...]:
    references = manifest.packages
    try:
        return tuple(
            parse_source_qualified_reference(reference).package_target
            for reference in references
        )
    except SourceError as exc:
        raise WorkspaceError(str(exc)) from exc


def workspace_references(manifest: WorkspaceManifest) -> tuple[str, ...]:
    return manifest.packages


def _canonical_json_bytes(value: Mapping[str, object]) -> bytes:
    try:
        return (
            json.dumps(
                dict(value),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            )
            + "\n"
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise WorkspaceError(f"Workspace artifact is not valid JSON: {exc}") from exc


def build_workspace_artifact_payloads(
    *,
    plan: object,
    lock: Mapping[str, object],
    cyclonedx: Mapping[str, object],
    spdx: Mapping[str, object] | None,
) -> dict[str, Mapping[str, object]]:
    to_dict = getattr(plan, "to_dict", None)
    if not callable(to_dict):
        raise WorkspaceError("Workspace operation has no serializable Plan v2")
    payloads: dict[str, Mapping[str, object]] = {
        "plan": to_dict(),
        "lock": dict(lock),
        "cyclonedx": dict(cyclonedx),
    }
    if spdx is not None:
        payloads["spdx"] = dict(spdx)
    return payloads


def validate_artifact_payloads(
    payloads: Mapping[str, Mapping[str, object]],
) -> None:
    if set(payloads) not in (
        {"plan", "lock", "cyclonedx"},
        {"plan", "lock", "cyclonedx", "spdx"},
    ):
        raise WorkspaceError("Workspace artifact payload set is incomplete")
    for name, payload in payloads.items():
        if not isinstance(payload, Mapping):
            raise WorkspaceError(f"Workspace {name} artifact must be an object")
        _canonical_json_bytes(payload)
    plan = payloads["plan"]
    if plan.get("schema_version") != 2 or not isinstance(plan.get("digest"), str):
        raise WorkspaceError("Workspace plan artifact is not a valid Plan v2")
    if payloads["cyclonedx"].get("bomFormat") != "CycloneDX":
        raise WorkspaceError("Workspace CycloneDX artifact is invalid")
    if "spdx" in payloads and payloads["spdx"].get("spdxVersion") != "SPDX-2.3":
        raise WorkspaceError("Workspace SPDX artifact is invalid")


_GENERATION_FILES = {
    "plan": "blackforge.plan.v2.json",
    "lock": "blackforge.lock.json",
    "cyclonedx": "blackforge.sbom.cdx.json",
    "spdx": "blackforge.sbom.spdx.json",
}


def write_generation_file_durable(
    path: Path,
    payload: Mapping[str, object],
) -> None:
    atomic_write_json_durable(path, dict(payload))


def workspace_generation_paths(
    root: Path,
    generation_id: str,
    *,
    include_spdx: bool,
) -> WorkspaceArtifactPaths:
    prefix = Path(".blackforge") / "artifacts" / generation_id
    return WorkspaceArtifactPaths(
        plan_v2=(prefix / _GENERATION_FILES["plan"]).as_posix(),
        lock=(prefix / _GENERATION_FILES["lock"]).as_posix(),
        cyclonedx_sbom=(prefix / _GENERATION_FILES["cyclonedx"]).as_posix(),
        spdx_sbom=(prefix / _GENERATION_FILES["spdx"]).as_posix()
        if include_spdx
        else None,
    )


def stage_workspace_generation(
    root: Path,
    *,
    generation_id: str,
    payloads: Mapping[str, Mapping[str, object]],
) -> StagedWorkspaceGeneration:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,191}", generation_id):
        raise WorkspaceError("Workspace artifact generation ID is unsafe")
    validate_artifact_payloads(payloads)
    workspace_root = root.absolute()
    artifacts_root = workspace_root / ".blackforge" / "artifacts"
    ensure_directory_durable(artifacts_root)
    staging = artifacts_root / f".{generation_id}.staging-{uuid.uuid4().hex}"
    final = artifacts_root / generation_id
    ensure_directory_durable(staging)
    file_digests: dict[str, str] = {}
    for logical_name in ("plan", "lock", "cyclonedx", "spdx"):
        payload = payloads.get(logical_name)
        if payload is None:
            continue
        filename = _GENERATION_FILES[logical_name]
        target = staging / filename
        write_generation_file_durable(target, payload)
        file_digests[filename] = sha256_file(target)
    artifact_manifest: dict[str, object] = {
        "schema_version": 1,
        "generation_id": generation_id,
        "files": file_digests,
    }
    artifact_manifest_path = staging / "artifact-manifest.json"
    write_generation_file_durable(artifact_manifest_path, artifact_manifest)
    manifest_digest = sha256_file(artifact_manifest_path)
    fsync_directory_durable(staging)
    return StagedWorkspaceGeneration(
        staging_path=staging,
        final_path=final,
        paths=workspace_generation_paths(
            workspace_root,
            generation_id,
            include_spdx="spdx" in payloads,
        ),
        artifact_manifest_sha256=manifest_digest,
    )


def commit_workspace_generation(
    root: Path,
    staged: StagedWorkspaceGeneration,
) -> WorkspaceArtifactPaths:
    artifacts_root = root.absolute() / ".blackforge" / "artifacts"
    expected_parent = artifacts_root.resolve()
    if staged.final_path.parent.resolve() != expected_parent:
        raise WorkspaceError("Workspace generation escaped its artifact root")
    if staged.final_path.exists():
        existing_manifest = staged.final_path / "artifact-manifest.json"
        if sha256_file(existing_manifest) != staged.artifact_manifest_sha256:
            raise WorkspaceError("Workspace artifact generation ID collision")
        return staged.paths
    os.replace(staged.staging_path, staged.final_path)
    fsync_directory_durable(artifacts_root)
    return staged.paths


def record_workspace_apply(
    root: Path,
    manifest: WorkspaceManifestV2,
    *,
    expected_manifest_sha256: str,
    operation: OperationResult,
    lock: Mapping[str, object],
    cyclonedx: Mapping[str, object],
    spdx: Mapping[str, object] | None = None,
) -> WorkspaceManifestV2:
    record = operation.record
    if record is None or record.phase != "completed":
        raise WorkspaceError("Only a completed transaction can update a workspace")
    if record.plan_digest != operation.plan.digest:
        raise WorkspaceError("Transaction does not match the reviewed plan")
    payloads = build_workspace_artifact_payloads(
        plan=operation.plan,
        lock=lock,
        cyclonedx=cyclonedx,
        spdx=spdx,
    )
    validate_artifact_payloads(payloads)
    staged = stage_workspace_generation(
        root,
        generation_id=f"{record.transaction_id}-{operation.plan.digest[:16]}",
        payloads=payloads,
    )
    workspace_root = root.absolute()
    with workspace_lock(workspace_root):
        source_path = workspace_manifest_path(workspace_root)
        source_bytes = read_bounded_workspace_bytes(source_path)
        if sha256_bytes(source_bytes) != expected_manifest_sha256:
            raise WorkspaceError("Workspace changed before artifact commit")
        current = parse_workspace_bytes(source_bytes)
        if not isinstance(current, WorkspaceManifestV2):
            raise WorkspaceError("Workspace schema changed before artifact commit")
        validate_workspace_v2(workspace_root, current)
        if current != manifest:
            raise WorkspaceError("Workspace value changed before artifact commit")
        paths = commit_workspace_generation(workspace_root, staged)
        updated = replace(
            current,
            artifacts=paths,
            last_application=WorkspaceApplyLink(
                plan_digest=operation.plan.digest,
                transaction_id=record.transaction_id,
            ),
        )
        validate_workspace_v2(workspace_root, updated)
        atomic_write_json_durable(source_path, updated.to_dict())
    return updated


def apply_workspace(
    root: Path,
    *,
    services: WorkspaceApplyServices,
    options: OperationOptions,
    confirmer: Confirmer,
) -> OperationResult:
    workspace_root = root.absolute()
    manifest = read_workspace(workspace_root)
    expected_sha256 = sha256_file(workspace_manifest_path(workspace_root))
    plan = prepare_operation(
        "install",
        workspace_references(manifest),
        services.backend,  # type: ignore[arg-type]
        options,
    )
    result = execute_operation(
        plan,
        services.backend,  # type: ignore[arg-type]
        services.journal,  # type: ignore[arg-type]
        options,
        confirmer=confirmer,
        state_lock=services.state_lock,  # type: ignore[arg-type]
    )
    if result.record is None or result.record.phase != "completed":
        return result
    if isinstance(manifest, WorkspaceManifestV1):
        return result
    record_workspace_apply(
        workspace_root,
        manifest,
        expected_manifest_sha256=expected_sha256,
        operation=result,
        lock=services.build_lock(result),
        cyclonedx=services.build_cyclonedx(result),
        spdx=services.build_spdx(result, manifest),
    )
    return result


def write_workspace_lock(
    root: Path, manifest: WorkspaceManifest, value: Mapping[str, object]
) -> Path:
    target = workspace_artifact_path(root, manifest.lockfile)
    atomic_write_json_durable(target, dict(value))
    return target


def write_workspace_sbom(
    root: Path, manifest: WorkspaceManifest, value: Mapping[str, object]
) -> Path:
    target = workspace_artifact_path(root, manifest.sbom)
    atomic_write_json_durable(target, dict(value))
    return target

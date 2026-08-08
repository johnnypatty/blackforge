"""Reproducible, data-only BlackForge workspaces."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import __version__
from .community import CommunityPresetError, resolve_community_preset
from .presets import Preset, PresetError, validate_preset
from .storage import atomic_write_json

WORKSPACE_SCHEMA_VERSION = 1
WORKSPACE_FILENAME = "blackforge.workspace.json"
DEFAULT_LOCKFILE = "blackforge.lock.json"
DEFAULT_SBOM = "blackforge.sbom.cdx.json"
MAX_WORKSPACE_BYTES = 128 * 1024
MAX_WORKSPACE_PACKAGES = 256
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,79}$")
_ALLOWED_KEYS = {
    "schema_version",
    "name",
    "packages",
    "preset",
    "snapshot_policy",
    "lockfile",
    "sbom",
    "generator",
}


class WorkspaceError(RuntimeError):
    """Raised when workspace data is unsafe, invalid, or unreadable."""


@dataclass(frozen=True, slots=True)
class WorkspaceManifest:
    schema_version: int
    name: str
    packages: tuple[str, ...]
    preset: dict[str, str] | None
    snapshot_policy: str
    lockfile: str
    sbom: str
    generator: str

    def __post_init__(self) -> None:
        if self.schema_version != WORKSPACE_SCHEMA_VERSION:
            raise WorkspaceError("Unsupported workspace schema")
        if not _NAME.fullmatch(self.name):
            raise WorkspaceError("Workspace name must be 1 to 80 safe characters")
        if not self.packages or len(self.packages) > MAX_WORKSPACE_PACKAGES:
            raise WorkspaceError(
                f"A workspace must contain 1 to {MAX_WORKSPACE_PACKAGES} packages"
            )
        if self.packages != tuple(sorted(set(self.packages))):
            raise WorkspaceError("Workspace packages must be sorted and unique")
        _validate_references(self.packages)
        if self.snapshot_policy not in {"off", "when-available"}:
            raise WorkspaceError("Snapshot policy must be off or when-available")
        if self.preset is not None:
            if set(self.preset) != {"id", "version"}:
                raise WorkspaceError("Workspace preset provenance is malformed")
            if not self.preset["id"] or not self.preset["version"]:
                raise WorkspaceError("Workspace preset provenance is incomplete")
        if not self.generator.startswith("blackforge/"):
            raise WorkspaceError("Workspace generator is invalid")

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
    def from_dict(cls, value: Any) -> WorkspaceManifest:
        if not isinstance(value, dict):
            raise WorkspaceError("Workspace manifest root must be an object")
        unexpected = sorted(set(value) - _ALLOWED_KEYS)
        if unexpected:
            raise WorkspaceError(f"Unsupported workspace fields: {unexpected}")
        try:
            packages = value["packages"]
            preset = value["preset"]
            if not isinstance(packages, list) or any(
                not isinstance(item, str) for item in packages
            ):
                raise TypeError("packages must be a list of strings")
            if preset is not None and not isinstance(preset, dict):
                raise TypeError("preset must be an object or null")
            return cls(
                schema_version=int(value["schema_version"]),
                name=str(value["name"]),
                packages=tuple(packages),
                preset={str(key): str(item) for key, item in preset.items()}
                if preset is not None
                else None,
                snapshot_policy=str(value["snapshot_policy"]),
                lockfile=str(value["lockfile"]),
                sbom=str(value["sbom"]),
                generator=str(value["generator"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise WorkspaceError(f"Malformed workspace manifest: {exc}") from exc


def _validate_references(packages: Iterable[str]) -> None:
    values = tuple(packages)
    try:
        validate_preset(
            Preset(
                id="workspace-validation",
                name="Workspace validation",
                description="Validate source-qualified workspace package references.",
                packages=values,
                categories=("workspace",),
            )
        )
    except PresetError as exc:
        raise WorkspaceError(str(exc)) from exc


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
    workspace_artifact_path(root, manifest.lockfile)
    workspace_artifact_path(root, manifest.sbom)


def build_workspace_manifest(
    path: Path,
    packages: Iterable[str],
    *,
    preset_id: str | None = None,
    snapshot_policy: str = "off",
) -> WorkspaceManifest:
    root = path.resolve()
    values = list(packages)
    provenance: dict[str, str] | None = None
    if preset_id:
        try:
            preset = resolve_community_preset(preset_id)
        except CommunityPresetError as exc:
            raise WorkspaceError(str(exc)) from exc
        values.extend(preset.packages)
        provenance = {
            "id": preset.id,
            "version": str(getattr(preset, "version", "1.0.0")),
        }
    normalized = tuple(sorted(set(values)))
    manifest = WorkspaceManifest(
        schema_version=WORKSPACE_SCHEMA_VERSION,
        name=root.name,
        packages=normalized,
        preset=provenance,
        snapshot_policy=snapshot_policy,
        lockfile=DEFAULT_LOCKFILE,
        sbom=DEFAULT_SBOM,
        generator=f"blackforge/{__version__}",
    )
    _validate_artifacts(root, manifest)
    return manifest


def create_workspace(
    path: Path,
    packages: Iterable[str],
    *,
    preset_id: str | None = None,
    snapshot_policy: str = "off",
    force: bool = False,
) -> WorkspaceManifest:
    root = path.resolve()
    manifest_path = root / WORKSPACE_FILENAME
    if manifest_path.exists() and not force:
        raise WorkspaceError(f"Workspace already exists: {manifest_path}")
    manifest = build_workspace_manifest(
        root,
        packages,
        preset_id=preset_id,
        snapshot_policy=snapshot_policy,
    )
    atomic_write_json(manifest_path, manifest.to_dict())
    return manifest


def read_workspace(path: Path) -> WorkspaceManifest:
    root = path.resolve()
    manifest_path = root / WORKSPACE_FILENAME
    try:
        if manifest_path.stat().st_size > MAX_WORKSPACE_BYTES:
            raise WorkspaceError(
                f"Workspace manifest exceeds {MAX_WORKSPACE_BYTES} bytes"
            )
        value = json.loads(manifest_path.read_text(encoding="utf-8"))
    except WorkspaceError:
        raise
    except (OSError, json.JSONDecodeError) as exc:
        raise WorkspaceError(f"Unable to read workspace {manifest_path}: {exc}") from exc
    manifest = WorkspaceManifest.from_dict(value)
    _validate_artifacts(root, manifest)
    return manifest


def workspace_targets(manifest: WorkspaceManifest) -> tuple[str, ...]:
    result: list[str] = []
    for reference in manifest.packages:
        if reference.startswith("arch:"):
            result.append(reference.removeprefix("arch:"))
        else:
            result.append(reference.removeprefix("blackarch:"))
    return tuple(result)


def write_workspace_lock(
    root: Path, manifest: WorkspaceManifest, value: Mapping[str, object]
) -> Path:
    target = workspace_artifact_path(root, manifest.lockfile)
    atomic_write_json(target, dict(value))
    return target


def write_workspace_sbom(
    root: Path, manifest: WorkspaceManifest, value: Mapping[str, object]
) -> Path:
    target = workspace_artifact_path(root, manifest.sbom)
    atomic_write_json(target, dict(value))
    return target

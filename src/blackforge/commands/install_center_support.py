from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from ..backend import BackendError, PacmanBackend
from ..catalog import Catalog
from ..install_center import (
    InstallCandidate,
    InstallCenterController,
    InstallCenterServices,
    ReadinessReport,
    SetupAction,
    SetupOutcome,
    probe_readiness,
)
from ..maintenance import load_bundled_maintenance, observation_freshness
from ..sources import (
    ArchTool,
    InstallReferenceResolver,
    InstallSource,
    SourceQualifiedReference,
    bundled_arch_catalog,
)
from ..storage import atomic_write_json_durable
from ..transactions import TransactionJournal
from ..tui import TuiError, TuiMetadata
from ..workspaces import create_workspace
from .common import _boolean_filter


def _build_tui_metadata(
    tools: Sequence[object], backend: PacmanBackend
) -> dict[str, TuiMetadata]:
    installed: dict[str, str] | None = None
    available: dict[str, str] | None = None
    if backend.supported:
        try:
            installed = backend.installed_packages()
            available = backend.available_packages()
        except BackendError:
            installed = None
            available = None
    maintenance = load_bundled_maintenance(required=True)
    result: dict[str, TuiMetadata] = {}
    for tool in tools:
        if isinstance(tool, ArchTool):
            reference = tool.id
            source = "arch"
            group = "unknown"
            status = "unknown"
            freshness = "unknown"
            checked_at = None
            repository_available = None if available is None else tool.name in available
        else:
            reference = tool.name
            source = "blackarch"
            evidence = maintenance.for_tool(tool.name)
            group = evidence.top_group
            status = evidence.status.value
            freshness = observation_freshness(evidence.checked_at)
            checked_at = (
                evidence.checked_at.isoformat() if evidence.checked_at else None
            )
            repository_available = (
                None
                if available is None or not backend.repo_enabled
                else tool.name in available
            )
        result[reference] = TuiMetadata(
            source=source,
            installed=None if installed is None else tool.name in installed,
            available=repository_available,
            maintenance_group=group,
            maintenance_status=status,
            maintenance_freshness=freshness,
            maintenance_checked_at=checked_at,
        )
    return result


def _build_install_center_controller(
    catalog: Catalog,
    backend: PacmanBackend,
) -> InstallCenterController:
    arch_catalog = bundled_arch_catalog()

    def readiness() -> ReadinessReport:
        return probe_readiness(backend)

    def apply_setup(action: SetupAction, confirmer) -> SetupOutcome:
        if action.key != "enable-blackarch":
            raise TuiError(f"Unsupported setup action: {action.key}")
        if backend.repo_enabled:
            return SetupOutcome(action.key, "unchanged", "BlackArch is already enabled")
        backend.require_supported()
        script, digest, _sha1, checksum_matched = backend.download_strap()
        try:
            if not checksum_matched:
                raise BackendError(
                    "The official BlackArch strap checksum did not match"
                )
            prompt = (
                "Enable the official BlackArch repository using verified strap.sh "
                f"SHA-256 {digest}?"
            )
            if action.requires_confirmation and not confirmer(prompt):
                return SetupOutcome(action.key, "cancelled", "Setup cancelled")
            result = backend.enable_repo(script)
            if result.returncode != 0:
                detail = result.stderr.strip() or result.stdout.strip()
                return SetupOutcome(
                    action.key,
                    "failed",
                    detail or f"Setup exited with status {result.returncode}",
                )
            return SetupOutcome(
                action.key,
                "completed",
                "The official BlackArch repository is now enabled",
            )
        finally:
            try:
                script.unlink()
            except OSError:
                pass

    def search(
        query: str,
        filters: dict[str, str],
    ) -> tuple[InstallCandidate, ...]:
        installed: dict[str, str] | None = None
        available: dict[str, str] | None = None
        if backend.supported:
            try:
                installed = backend.installed_packages()
                available = backend.available_packages()
            except BackendError:
                installed = None
                available = None
        maintenance = load_bundled_maintenance(required=True)
        terms = query.casefold().split()
        candidates: list[InstallCandidate] = []
        for tool in catalog.tools:
            reference = SourceQualifiedReference(
                InstallSource.BLACKARCH,
                "blackarch",
                tool.name,
            )
            evidence = maintenance.for_tool(tool.name)
            available_state = (
                None
                if available is None or not backend.repo_enabled
                else tool.name in available
            )
            candidates.append(
                InstallCandidate(
                    identity=reference.identity,
                    install_ref=reference,
                    name=tool.name,
                    source="blackarch",
                    repository="blackarch",
                    description=tool.description,
                    categories=(tool.category,),
                    commands=(),
                    version=tool.version or None,
                    download_size_bytes=None,
                    installed_size_bytes=None,
                    installed=None if installed is None else tool.name in installed,
                    available=available_state,
                    maintenance_group=evidence.top_group,
                    maintenance_status=evidence.status.value,
                    maintenance_freshness=observation_freshness(evidence.checked_at),
                    maintenance_checked_at=(
                        evidence.checked_at.isoformat() if evidence.checked_at else None
                    ),
                    file_evidence="Package file list is collected during planning",
                    runtime_evidence="Security tools are never executed by BlackForge",
                    health_summary=(
                        "Catalog and upstream-maintenance metadata only; runtime "
                        "compatibility is not claimed"
                    ),
                    installable=True,
                )
            )
        for tool in arch_catalog.tools:
            reference = SourceQualifiedReference(
                InstallSource.OFFICIAL_ARCH,
                tool.repository,
                tool.name,
            )
            candidates.append(
                InstallCandidate(
                    identity=reference.identity,
                    install_ref=reference,
                    name=tool.name,
                    source="official-arch",
                    repository=tool.repository,
                    description=tool.description,
                    categories=tool.categories,
                    commands=tool.commands,
                    version=tool.version,
                    download_size_bytes=None,
                    installed_size_bytes=None,
                    installed=None if installed is None else tool.name in installed,
                    available=None if available is None else tool.name in available,
                    maintenance_group="unknown",
                    maintenance_status="unknown",
                    maintenance_freshness="unknown",
                    maintenance_checked_at=None,
                    file_evidence=(
                        "Reviewed official Arch package metadata; the exact file list "
                        "is collected during planning"
                    ),
                    runtime_evidence="Security tools are never executed by BlackForge",
                    health_summary=(
                        "Signed reviewed package metadata; runtime compatibility is "
                        "not claimed"
                    ),
                    installable=True,
                )
            )

        def matches(candidate: InstallCandidate) -> bool:
            searchable = " ".join(
                (
                    candidate.identity,
                    candidate.name,
                    candidate.description,
                    *candidate.categories,
                )
            ).casefold()
            if terms and not all(term in searchable for term in terms):
                return False
            if filters.get("source") not in {None, candidate.source}:
                return False
            if filters.get("category") not in {None, *candidate.categories}:
                return False
            for field in ("installed", "available"):
                expected = filters.get(field)
                if expected is not None:
                    actual = _boolean_filter(getattr(candidate, field))
                    if actual != expected:
                        return False
            return filters.get("maintenance") in {
                None,
                candidate.maintenance_status,
            }

        return tuple(
            sorted(
                (candidate for candidate in candidates if matches(candidate)),
                key=lambda item: item.identity,
            )
        )

    def save_workspace(
        path: Path,
        items: Sequence[SourceQualifiedReference],
        force: bool,
    ):
        return create_workspace(
            path,
            [item.identity for item in items],
            force=force,
            blackarch=catalog,
            arch=arch_catalog,
        )

    def export_plan(path: Path, plan) -> Path:
        destination = path.absolute()
        atomic_write_json_durable(destination, plan.to_dict())
        return destination

    resolver = InstallReferenceResolver(blackarch=catalog, arch=arch_catalog)

    return InstallCenterController(
        InstallCenterServices(
            backend=backend,
            journal=TransactionJournal(),
            readiness=readiness,
            apply_setup=apply_setup,
            search=search,
            save_workspace=save_workspace,
            export_plan=export_plan,
            resolve_reference=lambda identity: resolver.resolve_many((identity,))[0],
        )
    )

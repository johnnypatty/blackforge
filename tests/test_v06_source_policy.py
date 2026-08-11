from __future__ import annotations

from dataclasses import dataclass, replace

import pytest

from blackforge import cli
from blackforge.catalog import Catalog, CatalogError, bundled_catalog
from blackforge.community import CommunityPreset, CommunityPresetError
from blackforge.install_center import (
    InstallCandidate,
    InstallCenterController,
    InstallCenterError,
    InstallCenterServices,
    ReadinessItem,
    ReadinessReport,
)
from blackforge.models import Tool
from blackforge.operations import OperationOptions
from blackforge.presets import Preset, PresetError, validate_preset
from blackforge.sources import (
    InstallReferenceResolver,
    InstallSource,
    SourceError,
    SourceQualifiedReference,
    bundled_arch_catalog,
    parse_source_qualified_reference,
)
from blackforge.tui import _handle_discovery_input
from blackforge.workspaces import (
    WorkspaceArtifactPaths,
    WorkspaceError,
    WorkspaceManifestV1,
    WorkspaceManifestV2,
    create_workspace,
    workspace_targets,
)


@dataclass(frozen=True)
class _IngressResult:
    exit_code: int
    mutations: tuple[str, ...]


def _metadata_candidate(identity: str) -> InstallCandidate:
    return InstallCandidate(
        identity=identity,
        install_ref=None,
        name=identity,
        source="metadata-only",
        repository="none",
        description="Untrusted metadata fixture",
        categories=("metadata",),
        commands=(),
        version=None,
        download_size_bytes=None,
        installed_size_bytes=None,
        installed=None,
        available=None,
        maintenance_group="unknown",
        maintenance_status="unknown",
        file_evidence="none",
        runtime_evidence="not executed",
        health_summary="Metadata only",
        installable=False,
    )


def _controller(identity: str, mutations: list[str]) -> InstallCenterController:
    ready = ReadinessItem("ready", "ready", "Ready")
    report = ReadinessReport(ready, ready, ready, ready, ready, ready, ())
    services = InstallCenterServices(
        backend=object(),  # type: ignore[arg-type]
        journal=object(),  # type: ignore[arg-type]
        readiness=lambda: report,
        apply_setup=lambda *_args: mutations.append("setup"),  # type: ignore[arg-type,return-value]
        search=lambda _query, _filters: (_metadata_candidate(identity),),
        save_workspace=lambda *_args: mutations.append("workspace"),  # type: ignore[arg-type,return-value]
        export_plan=lambda *_args: mutations.append("export"),  # type: ignore[arg-type,return-value]
        resolve_reference=lambda value: InstallReferenceResolver(
            bundled_catalog(), bundled_arch_catalog()
        ).resolve_many((value,))[0],
    )
    controller = InstallCenterController(services)
    controller.start()
    controller.continue_to_discovery()
    return controller


def _invoke_ingress(ingress: str, reference: str) -> _IngressResult:
    mutations: list[str] = []
    try:
        if ingress == "cli":
            return _IngressResult(
                cli.run(["--yes", "--dry-run", "install", reference]),
                tuple(mutations),
            )
        if ingress == "install-center":
            _controller(reference, mutations).toggle(reference)
        elif ingress == "tui":
            controller = _controller(reference, mutations)
            _handle_discovery_input(
                None,
                controller,
                ord(" "),
                OperationOptions(dry_run=True),
            )
        elif ingress == "preset":
            validate_preset(
                Preset("ingress", "Ingress", "Policy fixture", (reference,), ("test",))
            )
        elif ingress == "community":
            CommunityPreset.from_dict(
                {
                    "schema_version": 1,
                    "id": "ingress-test",
                    "name": "Ingress",
                    "description": "Policy fixture",
                    "authors": ["@tester"],
                    "tags": ["test"],
                    "packages": [reference],
                    "license": "MIT",
                    "reviewed": False,
                }
            )
        elif ingress == "workspace-v1":
            WorkspaceManifestV1(
                1,
                "ingress",
                (reference,),
                None,
                "off",
                "blackforge.lock.json",
                "blackforge.sbom.cdx.json",
                "blackforge/0.5.0",
            )
        elif ingress == "workspace-v2":
            WorkspaceManifestV2(
                2,
                "ingress",
                (reference,),
                (),
                None,
                "off",
                WorkspaceArtifactPaths(
                    "blackforge.plan-v2.json",
                    "blackforge.lock.json",
                    "blackforge.sbom.cdx.json",
                    None,
                ),
                None,
                "blackforge/0.6.0",
            )
        else:
            raise AssertionError(f"Unknown ingress fixture: {ingress}")
    except (
        CatalogError,
        CommunityPresetError,
        InstallCenterError,
        PresetError,
        SourceError,
        WorkspaceError,
    ):
        return _IngressResult(2, tuple(mutations))
    return _IngressResult(0, tuple(mutations))


@pytest.mark.parametrize(
    ("identity", "target", "source"),
    [
        ("blackarch:amass", "blackarch/amass", InstallSource.BLACKARCH),
        ("arch:extra/nmap", "extra/nmap", InstallSource.OFFICIAL_ARCH),
    ],
)
def test_source_qualified_reference_round_trip(identity, target, source):
    value = parse_source_qualified_reference(identity)

    assert value.identity == identity
    assert value.package_target == target
    assert value.source is source


@pytest.mark.parametrize(
    "value",
    [
        "aur:aide",
        "aur-metadata:aide",
        "https://example.test/tool",
        "tool.pkg.tar.zst",
        "./PKGBUILD",
        "../archive.tar.gz",
        "nmap",
    ],
)
def test_install_reference_rejects_nonrepository_sources(value):
    with pytest.raises(SourceError):
        parse_source_qualified_reference(value)


def test_resolver_requires_reviewed_catalog_membership():
    resolver = InstallReferenceResolver(
        blackarch=bundled_catalog(),
        arch=bundled_arch_catalog(),
    )

    assert resolver.resolve_many(["arch:extra/nmap"]) == (
        SourceQualifiedReference(
            source=InstallSource.OFFICIAL_ARCH,
            repository="extra",
            name="nmap",
        ),
    )
    with pytest.raises(SourceError, match="reviewed"):
        resolver.resolve_many(["arch:extra/arbitrary"])


def test_legacy_bare_blackarch_requires_explicit_compatibility_mode():
    resolver = InstallReferenceResolver(
        blackarch=bundled_catalog(),
        arch=bundled_arch_catalog(),
    )

    with pytest.raises(SourceError, match="source-qualified"):
        resolver.resolve_many(["amass"])

    resolved = resolver.resolve_many(
        ["amass"], allow_legacy_bare_blackarch=True
    )
    assert tuple(item.identity for item in resolved) == ("blackarch:amass",)


def test_legacy_bare_name_rejects_cross_source_ambiguity():
    blackarch = Catalog(
        tools=[
            Tool(
                name="nmap",
                version="test",
                description="collision fixture",
                category="blackarch-scanner",
            )
        ],
        source="https://www.blackarch.org/tools.html",
        fetched_at="2026-08-11T00:00:00+00:00",
    )
    resolver = InstallReferenceResolver(
        blackarch=blackarch,
        arch=bundled_arch_catalog(),
    )

    with pytest.raises(SourceError, match="ambiguous"):
        resolver.resolve_many(["nmap"], allow_legacy_bare_blackarch=True)

    assert tuple(
        item.identity
        for item in resolver.resolve_many(
            ["blackarch:nmap", "arch:extra/nmap"]
        )
    ) == ("arch:extra/nmap", "blackarch:nmap")


def test_resolver_deduplicates_and_sorts_canonical_identities():
    resolver = InstallReferenceResolver(
        blackarch=bundled_catalog(),
        arch=bundled_arch_catalog(),
    )

    resolved = resolver.resolve_many(
        ["blackarch:amass", "arch:extra/nmap", "blackarch:amass"]
    )

    assert tuple(item.identity for item in resolved) == (
        "arch:extra/nmap",
        "blackarch:amass",
    )


def test_preset_resolution_uses_the_central_qualified_target_policy():
    preset = Preset(
        id="source-policy-test",
        name="Source policy test",
        description="Exercise both reviewed repository sources.",
        packages=("blackarch:amass", "arch:extra/nmap"),
        categories=("test",),
    )

    resolved = validate_preset(preset)

    assert tuple(package.package_target for package in resolved) == (
        "blackarch/amass",
        "extra/nmap",
    )


def test_preset_resolution_rejects_valid_but_unreviewed_identity():
    preset = Preset(
        id="unreviewed-test",
        name="Unreviewed test",
        description="A syntactically valid package must still be reviewed.",
        packages=("arch:extra/arbitrary",),
        categories=("test",),
    )

    with pytest.raises(PresetError, match="reviewed"):
        validate_preset(preset)


def test_workspace_targets_keep_repository_qualification(tmp_path):
    manifest = create_workspace(
        tmp_path / "workspace",
        ["blackarch:amass", "arch:extra/nmap"],
    )

    assert workspace_targets(manifest) == ("extra/nmap", "blackarch/amass")


@pytest.mark.parametrize(
    "ingress",
    (
        "cli",
        "install-center",
        "tui",
        "preset",
        "community",
        "workspace-v1",
        "workspace-v2",
    ),
)
@pytest.mark.parametrize(
    "reference",
    (
        "aur:aide",
        "arch:extra/arbitrary",
        "https://example.test/tool",
        "./PKGBUILD",
        "tool.tar.gz",
    ),
)
def test_noninstallable_sources_are_rejected_everywhere(
    ingress: str,
    reference: str,
) -> None:
    result = _invoke_ingress(ingress, reference)

    assert result.exit_code == 2
    assert result.mutations == ()


def test_install_center_rechecks_reviewed_membership_at_selection() -> None:
    reference = SourceQualifiedReference(
        InstallSource.OFFICIAL_ARCH,
        "extra",
        "arbitrary",
    )
    candidate = replace(
        _metadata_candidate(reference.identity),
        install_ref=reference,
        installable=True,
    )
    mutations: list[str] = []
    controller = _controller(reference.identity, mutations)
    controller.state = replace(controller.state, candidates=(candidate,))

    with pytest.raises(InstallCenterError, match="reviewed"):
        controller.toggle(reference.identity)
    assert mutations == []

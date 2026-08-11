from __future__ import annotations

from pathlib import Path

import pytest

from blackforge.catalog import bundled_catalog
from blackforge.install_center import (
    InstallCandidate,
    InstallCenterController,
    InstallCenterError,
    InstallCenterServices,
    InstallCenterStage,
    ReadinessItem,
    ReadinessReport,
    SetupAction,
    SetupOutcome,
)
from blackforge.operations import OperationOptions
from blackforge.sources import (
    InstallReferenceResolver,
    InstallSource,
    SourceQualifiedReference,
    bundled_arch_catalog,
)
from blackforge.transactions import TransactionJournal


class _Backend:
    def __init__(self) -> None:
        self.resolver = InstallReferenceResolver(
            bundled_catalog(), bundled_arch_catalog()
        )

    def resolve_references(self, values):
        return self.resolver.resolve_many(values)

    def operation_targets(self, operation, references):
        assert operation == "install"
        return tuple(reference.package_target for reference in references)

    def plan_evidence(self, _operation, targets, *, purge=False):
        assert purge is False
        packages = []
        for target in targets:
            repository, name = target.split("/", maxsplit=1)
            packages.append(
                {
                    "reference": (
                        f"blackarch:{name}"
                        if repository == "blackarch"
                        else f"arch:{repository}/{name}"
                    ),
                    "target": target,
                    "name": name,
                    "repository": repository,
                    "current_version": "",
                    "target_version": "1-1",
                    "architecture": "x86_64",
                    "dependencies": [],
                    "conflicts": [],
                    "replaces": [],
                    "removes": [],
                    "download_size_bytes": 10,
                    "installed_size_bytes": 20,
                    "filename": f"{name}-1-1-x86_64.pkg.tar.zst",
                    "sha256": "a" * 64,
                    "signature": "trusted",
                }
            )
        return {"packages": packages, "warnings": []}

    def installed_packages(self):
        return {}

    def state_fingerprint(self):
        return {
            "pacman_config_sha256": "b" * 64,
            "repository_order": ["blackarch", "extra"],
            "database_sha256": [
                ["blackarch", "c" * 64],
                ["extra", "d" * 64],
            ],
            "architecture": "x86_64",
            "signature_policies": [
                {
                    "repository": repository,
                    "package_required": True,
                    "package_trusted_only": True,
                    "database_required": True,
                    "effective_siglevel": ["Required", "TrustedOnly"],
                }
                for repository in ("blackarch", "extra")
            ],
            "keyring_sha256": "e" * 64,
            "keyring_ready": True,
        }

    def require_signature_policy(self, _operation, _references, _state):
        return None

    def transaction_argv(self, _operation, targets, *, purge=False):
        assert purge is False
        return ("pacman", "-S", "--needed", "--noconfirm", "--", *targets)


def _candidate(identity: str, *, installable: bool = True) -> InstallCandidate:
    resolver = InstallReferenceResolver(bundled_catalog(), bundled_arch_catalog())
    if identity == "blackarch:nmap":
        reference = SourceQualifiedReference(
            InstallSource.BLACKARCH, "blackarch", "nmap"
        )
    else:
        reference = resolver.resolve_many([identity])[0] if installable else None
    name = identity.rsplit("/", maxsplit=1)[-1].split(":", maxsplit=1)[-1]
    return InstallCandidate(
        identity=identity,
        install_ref=reference,
        name=name,
        source="aur-metadata" if not installable else reference.source.value,
        repository="aur" if not installable else reference.repository,
        description=f"{name} metadata",
        categories=("scanner",),
        commands=(name,),
        version="1-1",
        download_size_bytes=10,
        installed_size_bytes=20,
        installed=False,
        available=True,
        maintenance_group="current",
        maintenance_status="current",
        file_evidence="package metadata",
        runtime_evidence="not executed",
        health_summary="reviewed metadata; runtime not tested",
        installable=installable,
    )


def _readiness() -> ReadinessReport:
    ok = lambda key: ReadinessItem(key, "ready", f"{key} ready")
    return ReadinessReport(
        platform=ok("platform"),
        pacman=ok("pacman"),
        blackarch_repository=ReadinessItem(
            "blackarch_repository",
            "missing",
            "BlackArch is not configured",
            "enable-blackarch",
        ),
        keyring=ok("keyring"),
        user_state=ok("user_state"),
        completions=ok("completions"),
        actions=(SetupAction("enable-blackarch", "Enable BlackArch", True),),
    )


def _controller(*candidates: InstallCandidate, tmp_path: Path) -> InstallCenterController:
    backend = _Backend()
    values = tuple(candidates)
    services = InstallCenterServices(
        backend=backend,
        journal=TransactionJournal(tmp_path / "transactions.json"),
        readiness=_readiness,
        apply_setup=lambda action, _confirm: SetupOutcome(
            action.key, "completed", "Setup completed"
        ),
        search=lambda query, _filters: tuple(
            item for item in values if query.casefold() in item.name.casefold()
        ),
        save_workspace=lambda _path, _items, _force: object(),
        export_plan=lambda path, _plan: path,
        resolve_reference=lambda identity: next(
            item.install_ref
            for item in values
            if item.identity == identity and item.install_ref is not None
        ),
    )
    return InstallCenterController(services)


def test_cart_keeps_same_name_from_two_sources_distinct(tmp_path: Path):
    controller = _controller(
        _candidate("blackarch:nmap"),
        _candidate("arch:extra/nmap"),
        tmp_path=tmp_path,
    )
    controller.search("nmap")

    controller.toggle("blackarch:nmap")
    controller.toggle("arch:extra/nmap")

    assert controller.state.cart.references == (
        "arch:extra/nmap",
        "blackarch:nmap",
    )


def test_aur_metadata_can_be_inspected_but_not_selected(tmp_path: Path):
    controller = _controller(
        _candidate("aur-metadata:aide", installable=False),
        tmp_path=tmp_path,
    )
    controller.search("aide")

    controller.inspect("aur-metadata:aide")
    with pytest.raises(InstallCenterError, match="metadata-only"):
        controller.toggle("aur-metadata:aide")


def test_new_user_reaches_review_without_knowing_setup_commands(tmp_path: Path):
    controller = _controller(
        _candidate("arch:extra/nmap"),
        tmp_path=tmp_path,
    )

    controller.start()
    controller.continue_to_discovery()
    controller.search("nmap")
    controller.toggle("arch:extra/nmap")
    controller.review(OperationOptions(dry_run=True))

    assert controller.state.stage is InstallCenterStage.REVIEW
    assert controller.state.plan is not None
    assert controller.state.plan.requested == ("arch:extra/nmap",)


def test_setup_is_a_separate_action_and_returns_to_readiness(tmp_path: Path):
    controller = _controller(_candidate("arch:extra/nmap"), tmp_path=tmp_path)
    controller.start()

    state = controller.apply_setup("enable-blackarch", lambda _prompt: True)

    assert state.stage is InstallCenterStage.READINESS
    assert state.result is not None
    assert state.result.kind == "setup"


def test_filter_values_are_validated_before_search(tmp_path: Path):
    controller = _controller(_candidate("arch:extra/nmap"), tmp_path=tmp_path)

    controller.set_filter("source", "official-arch")
    assert dict(controller.state.filters) == {"source": "official-arch"}
    with pytest.raises(InstallCenterError, match="filter"):
        controller.set_filter("source", "internet")


def test_save_and_export_results_keep_the_written_path(tmp_path: Path):
    controller = _controller(_candidate("arch:extra/nmap"), tmp_path=tmp_path)
    controller.search("nmap")
    controller.toggle("arch:extra/nmap")
    controller.review(OperationOptions(dry_run=True))

    exported = tmp_path / "plan.json"
    assert controller.export_plan(exported).result.path == exported
    workspace = tmp_path / "workspace"
    assert controller.save_workspace(workspace).result.path == workspace

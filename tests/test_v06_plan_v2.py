from __future__ import annotations

from dataclasses import replace

import pytest

from blackforge.catalog import bundled_catalog
from blackforge.plan_v2 import (
    PackageResolution,
    PlanError,
    RepositorySignaturePolicy,
    SnapshotExpectation,
    StateFingerprint,
    TransactionPlan,
    build_plan_v2,
    compare_plans,
    plan_digest,
    revalidate_plan,
)
from blackforge.snapshots import assess_snapshot
from blackforge.sources import InstallReferenceResolver, bundled_arch_catalog


def _signature_policy(repository: str) -> RepositorySignaturePolicy:
    return RepositorySignaturePolicy(
        repository=repository,
        package_required=True,
        package_trusted_only=True,
        database_required=False,
        effective_siglevel=("Required", "TrustedOnly"),
    )


def state_fingerprint() -> StateFingerprint:
    return StateFingerprint(
        pacman_config_sha256="a" * 64,
        repository_order=("core", "extra", "blackarch"),
        database_sha256=(("blackarch", "b" * 64), ("extra", "c" * 64)),
        architecture="x86_64",
        signature_policies=(
            _signature_policy("blackarch"),
            _signature_policy("core"),
            _signature_policy("extra"),
        ),
        keyring_sha256="d" * 64,
        keyring_ready=True,
    )


def transaction_plan(
    *, created_at: str = "2026-08-09T00:00:00Z"
) -> TransactionPlan:
    candidate = TransactionPlan(
        schema_version=2,
        blackforge_version="0.6.0",
        operation="install",
        created_at=created_at,
        requested=("arch:extra/nmap", "blackarch:amass"),
        requested_targets=("extra/nmap", "blackarch/amass"),
        packages=(
            PackageResolution(
                reference="arch:extra/nmap",
                target="extra/nmap",
                name="nmap",
                repository="extra",
                current_version="",
                target_version="7.99-3",
                architecture="x86_64",
                filename="nmap-7.99-3-x86_64.pkg.tar.zst",
                sha256="e" * 64,
                signature="trusted",
            ),
            PackageResolution(
                reference="blackarch:amass",
                target="blackarch/amass",
                name="amass",
                repository="blackarch",
                current_version="",
                target_version="4.2.0-1",
                architecture="x86_64",
                filename="amass-4.2.0-1-x86_64.pkg.tar.zst",
                sha256="f" * 64,
                signature="trusted",
            ),
        ),
        installed_before=(("filesystem", "2026.1-1"),),
        state=state_fingerprint(),
        snapshot=SnapshotExpectation(
            policy="optional",
            ready=True,
            coverage="root",
            reason="snapper root configuration is ready",
        ),
        purge=False,
        stage_downloads=False,
        stage_cache_dir=None,
        max_download_attempts=3,
        apply_argv=(
            "pacman",
            "-S",
            "--needed",
            "--noconfirm",
            "--",
            "extra/nmap",
            "blackarch/amass",
        ),
        warnings=(),
        digest="",
    )
    return replace(candidate, digest=plan_digest(candidate))


def test_plan_digest_ignores_timestamp_but_binds_security_fields():
    first = transaction_plan(created_at="2026-08-09T00:00:00Z")
    later = replace(first, created_at="2026-08-10T00:00:00Z")
    changed = replace(
        first,
        state=replace(first.state, repository_order=("core", "extra")),
    )

    assert plan_digest(first) == plan_digest(later)
    assert plan_digest(first) != plan_digest(changed)


def test_plan_serialization_is_sorted_and_source_qualified():
    value = transaction_plan().to_dict()

    assert value["schema_version"] == 2
    assert value["requested"] == ["arch:extra/nmap", "blackarch:amass"]
    assert value["packages"][0]["target"] == "extra/nmap"
    assert TransactionPlan.from_dict(value) == transaction_plan()


def test_compare_plans_reports_package_and_database_drift():
    confirmed = transaction_plan()
    current = replace(
        confirmed,
        packages=(
            replace(confirmed.packages[0], target_version="8.0-1"),
            confirmed.packages[1],
        ),
        state=replace(
            confirmed.state,
            database_sha256=(("blackarch", "b" * 64), ("extra", "f" * 64)),
        ),
    )

    drift = compare_plans(confirmed, current)

    assert drift.safe is False
    assert drift.changed_fields == ("packages", "state.database_sha256")


def test_plan_reader_rejects_unknown_fields_and_digest_tampering():
    value = transaction_plan().to_dict()
    value["execute"] = ["curl", "https://example.test"]
    with pytest.raises(PlanError, match="unknown"):
        TransactionPlan.from_dict(value)

    value = transaction_plan().to_dict()
    value["purge"] = True
    with pytest.raises(PlanError, match="purge|digest"):
        TransactionPlan.from_dict(value)


def test_install_plan_rejects_untrusted_package_signature_policy():
    plan = transaction_plan()
    policies = list(plan.state.signature_policies)
    policies[-1] = replace(
        policies[-1],
        package_trusted_only=False,
        effective_siglevel=("Required", "TrustAll"),
    )

    with pytest.raises(PlanError, match="trusted"):
        replace(plan, state=replace(plan.state, signature_policies=tuple(policies)))


def test_refresh_plan_has_one_exact_noninteractive_argv():
    candidate = TransactionPlan(
        schema_version=2,
        blackforge_version="0.6.0",
        operation="refresh",
        created_at="2026-08-09T00:00:00Z",
        requested=(),
        requested_targets=(),
        packages=(),
        installed_before=(("filesystem", "2026.1-1"),),
        state=state_fingerprint(),
        snapshot=SnapshotExpectation("off", None, "none", "disabled"),
        purge=False,
        stage_downloads=False,
        stage_cache_dir=None,
        max_download_attempts=1,
        apply_argv=("pacman", "-Sy", "--noconfirm"),
        warnings=("Repository databases will change; packages will not",),
        digest="",
    )

    plan = replace(candidate, digest=plan_digest(candidate))

    assert TransactionPlan.from_dict(plan.to_dict()) == plan


class _PlanBackend:
    def __init__(self) -> None:
        self.resolver = InstallReferenceResolver(
            blackarch=bundled_catalog(),
            arch=bundled_arch_catalog(),
        )

    def resolve_references(self, references):
        return self.resolver.resolve_many(references)

    def operation_targets(self, operation, references):
        if operation == "remove":
            return tuple(reference.name for reference in references)
        if operation in {"refresh", "upgrade"} and not references:
            return ()
        return tuple(reference.package_target for reference in references)

    def plan_evidence(self, operation, targets, *, purge=False):
        if operation in {"refresh", "remove"}:
            return {
                "packages": [],
                "warnings": ["repository provenance is unavailable"]
                if operation == "remove"
                else [],
            }
        packages = []
        for target in targets:
            repository, name = target.split("/", maxsplit=1)
            packages.append(
                {
                    "reference": f"blackarch:{name}"
                    if repository == "blackarch"
                    else f"arch:{repository}/{name}",
                    "target": target,
                    "name": name,
                    "repository": repository,
                    "current_version": "",
                    "target_version": "1.0-1",
                    "architecture": "x86_64",
                    "dependencies": [],
                    "conflicts": [],
                    "replaces": [],
                    "removes": [],
                    "download_size_bytes": 1,
                    "installed_size_bytes": None,
                    "filename": f"{name}-1.0-1-x86_64.pkg.tar.zst",
                    "sha256": "a" * 64,
                    "signature": "trusted",
                }
            )
        return {"packages": packages, "warnings": []}

    def installed_packages(self):
        return {"amass": "0.9-1", "filesystem": "2026.1-1"}

    def state_fingerprint(self):
        return state_fingerprint().to_dict()

    def require_signature_policy(self, operation, references, state):
        assert state.keyring_ready is True

    def transaction_argv(self, operation, targets, *, purge=False):
        if operation == "refresh":
            return ("pacman", "-Sy", "--noconfirm")
        if operation == "upgrade" and not targets:
            return ("pacman", "-Su", "--noconfirm")
        if operation == "remove":
            return (
                "pacman",
                "-Rns" if purge else "-R",
                "--noconfirm",
                "--",
                *targets,
            )
        return (
            "pacman",
            "-S",
            "--needed",
            "--noconfirm",
            "--",
            *targets,
        )


def test_build_plan_v2_resolves_sources_and_binds_installed_state():
    plan = build_plan_v2(
        "install",
        ["blackarch:amass", "arch:extra/nmap"],
        _PlanBackend(),
        SnapshotExpectation("off", None, "none", "disabled"),
        now=lambda: "2026-08-11T00:00:00Z",
    )

    assert plan.requested == ("arch:extra/nmap", "blackarch:amass")
    assert plan.requested_targets == ("extra/nmap", "blackarch/amass")
    assert plan.packages[1].current_version == "0.9-1"
    assert plan.digest == plan_digest(plan)


def test_build_remove_plan_keeps_identity_but_uses_installed_name():
    plan = build_plan_v2(
        "remove",
        ["arch:extra/nmap"],
        _PlanBackend(),
        SnapshotExpectation("off", None, "none", "disabled"),
        purge=True,
    )

    assert plan.requested == ("arch:extra/nmap",)
    assert plan.requested_targets == ("nmap",)
    assert any("repository provenance" in warning for warning in plan.warnings)
    assert plan.apply_argv[-2:] == ("--", "nmap")


def test_revalidate_plan_preserves_bound_options_and_reports_state_drift(
    tmp_path,
):
    backend = _PlanBackend()
    assessment = assess_snapshot("optional")
    snapshot = SnapshotExpectation(
        assessment.policy,
        assessment.ready,
        assessment.coverage,
        assessment.reason,
    )
    confirmed = build_plan_v2(
        "install",
        ["arch:extra/nmap"],
        backend,
        snapshot,
        stage_downloads=True,
        stage_cache_dir=str((tmp_path / "cache").absolute()),
        max_download_attempts=2,
    )

    current, drift = revalidate_plan(confirmed, backend)

    assert drift.safe is True
    assert current.stage_downloads is True
    assert current.stage_cache_dir == confirmed.stage_cache_dir
    assert current.max_download_attempts == 2

    original = backend.state_fingerprint

    def changed_state():
        value = original()
        value["database_sha256"] = [["extra", "f" * 64]]
        return value

    backend.state_fingerprint = changed_state
    _, drift = revalidate_plan(confirmed, backend)
    assert drift.changed_fields == ("state.database_sha256",)

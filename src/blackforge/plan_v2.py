"""Canonical, source-qualified package transaction plans."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from . import __version__
from .sources import SourceQualifiedReference, parse_source_qualified_reference

PLAN_SCHEMA_VERSION = 2
OPERATIONS = frozenset({"install", "remove", "upgrade", "refresh"})
SNAPSHOT_POLICIES = frozenset({"off", "optional", "required"})
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SEMVER = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")
_PACKAGE = re.compile(r"^[a-z0-9][a-z0-9@._+:-]*$")
_REPOSITORY = re.compile(r"^[a-z][a-z0-9-]*$")


class PlanError(RuntimeError):
    """Raised when Plan v2 data is incomplete, unsafe, or inconsistent."""


def _mapping(value: object, keys: set[str], *, field: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise PlanError(f"{field} must be an object")
    unknown = sorted(set(value) - keys)
    missing = sorted(keys - set(value))
    if unknown:
        raise PlanError(f"{field} has unknown fields: {unknown}")
    if missing:
        raise PlanError(f"{field} is missing fields: {missing}")
    return value


def _strings(value: object, *, field: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or any(
        not isinstance(item, str) for item in value
    ):
        raise PlanError(f"{field} must be a list of strings")
    return tuple(value)


def _pairs(value: object, *, field: str) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, (list, tuple)):
        raise PlanError(f"{field} must be a list of pairs")
    result: list[tuple[str, str]] = []
    for item in value:
        if (
            not isinstance(item, (list, tuple))
            or len(item) != 2
            or not all(isinstance(part, str) for part in item)
        ):
            raise PlanError(f"{field} must contain string pairs")
        result.append((item[0], item[1]))
    return tuple(result)


def _nonnegative_size(value: object, *, field: str) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise PlanError(f"{field} must be a nonnegative integer or null")
    return value


def _validate_sorted_unique(values: Sequence[str], *, field: str) -> None:
    if tuple(values) != tuple(sorted(set(values))):
        raise PlanError(f"{field} must be sorted and unique")


@dataclass(frozen=True, slots=True)
class PackageResolution:
    reference: str
    target: str
    name: str
    repository: str
    current_version: str
    target_version: str
    architecture: str
    dependencies: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()
    replaces: tuple[str, ...] = ()
    removes: tuple[str, ...] = ()
    download_size_bytes: int | None = None
    installed_size_bytes: int | None = None
    filename: str = ""
    sha256: str = ""
    signature: str = ""

    def __post_init__(self) -> None:
        try:
            identity = parse_source_qualified_reference(self.reference)
        except RuntimeError as exc:
            raise PlanError(str(exc)) from exc
        if self.target != identity.package_target:
            raise PlanError(
                f"Package target {self.target!r} does not match {self.reference!r}"
            )
        if self.name != identity.name or self.repository != identity.repository:
            raise PlanError("Package identity fields disagree")
        for field, values in (
            ("dependencies", self.dependencies),
            ("conflicts", self.conflicts),
            ("replaces", self.replaces),
            ("removes", self.removes),
        ):
            _validate_sorted_unique(values, field=f"package.{field}")
        _nonnegative_size(self.download_size_bytes, field="download_size_bytes")
        _nonnegative_size(self.installed_size_bytes, field="installed_size_bytes")
        if self.sha256 and not _SHA256.fullmatch(self.sha256):
            raise PlanError("Package SHA-256 is invalid")
        if self.filename and (Path(self.filename).name != self.filename or "/" in self.filename):
            raise PlanError("Package filename must not contain a path")
        if any("\x00" in value for value in (self.current_version, self.target_version, self.architecture, self.signature)):
            raise PlanError("Package evidence contains a NUL character")

    def to_dict(self) -> dict[str, object]:
        value = asdict(self)
        for field in ("dependencies", "conflicts", "replaces", "removes"):
            value[field] = list(value[field])
        return value

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> PackageResolution:
        fields = {
            "reference",
            "target",
            "name",
            "repository",
            "current_version",
            "target_version",
            "architecture",
            "dependencies",
            "conflicts",
            "replaces",
            "removes",
            "download_size_bytes",
            "installed_size_bytes",
            "filename",
            "sha256",
            "signature",
        }
        item = _mapping(value, fields, field="packages[]")
        return cls(
            reference=str(item["reference"]),
            target=str(item["target"]),
            name=str(item["name"]),
            repository=str(item["repository"]),
            current_version=str(item["current_version"]),
            target_version=str(item["target_version"]),
            architecture=str(item["architecture"]),
            dependencies=_strings(item["dependencies"], field="dependencies"),
            conflicts=_strings(item["conflicts"], field="conflicts"),
            replaces=_strings(item["replaces"], field="replaces"),
            removes=_strings(item["removes"], field="removes"),
            download_size_bytes=_nonnegative_size(
                item["download_size_bytes"], field="download_size_bytes"
            ),
            installed_size_bytes=_nonnegative_size(
                item["installed_size_bytes"], field="installed_size_bytes"
            ),
            filename=str(item["filename"]),
            sha256=str(item["sha256"]),
            signature=str(item["signature"]),
        )


@dataclass(frozen=True, slots=True)
class RepositorySignaturePolicy:
    repository: str
    package_required: bool
    package_trusted_only: bool
    database_required: bool
    effective_siglevel: tuple[str, ...]

    def __post_init__(self) -> None:
        if not _REPOSITORY.fullmatch(self.repository):
            raise PlanError(f"Invalid repository policy name: {self.repository!r}")
        if not self.effective_siglevel or any(
            not isinstance(item, str) or not item for item in self.effective_siglevel
        ):
            raise PlanError("Repository signature policy is empty")

    def to_dict(self) -> dict[str, object]:
        return {
            "repository": self.repository,
            "package_required": self.package_required,
            "package_trusted_only": self.package_trusted_only,
            "database_required": self.database_required,
            "effective_siglevel": list(self.effective_siglevel),
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> RepositorySignaturePolicy:
        item = _mapping(
            value,
            {
                "repository",
                "package_required",
                "package_trusted_only",
                "database_required",
                "effective_siglevel",
            },
            field="signature_policies[]",
        )
        for key in ("package_required", "package_trusted_only", "database_required"):
            if type(item[key]) is not bool:
                raise PlanError(f"{key} must be boolean")
        return cls(
            repository=str(item["repository"]),
            package_required=item["package_required"],
            package_trusted_only=item["package_trusted_only"],
            database_required=item["database_required"],
            effective_siglevel=_strings(
                item["effective_siglevel"], field="effective_siglevel"
            ),
        )


@dataclass(frozen=True, slots=True)
class StateFingerprint:
    pacman_config_sha256: str
    repository_order: tuple[str, ...]
    database_sha256: tuple[tuple[str, str], ...]
    architecture: str
    signature_policies: tuple[RepositorySignaturePolicy, ...]
    keyring_sha256: str
    keyring_ready: bool

    def __post_init__(self) -> None:
        for field, digest in (
            ("pacman configuration", self.pacman_config_sha256),
            ("keyring", self.keyring_sha256),
        ):
            if not _SHA256.fullmatch(digest):
                raise PlanError(f"{field} SHA-256 is invalid")
        if len(self.repository_order) != len(set(self.repository_order)) or any(
            not _REPOSITORY.fullmatch(repository)
            for repository in self.repository_order
        ):
            raise PlanError("repository_order must contain unique repository names")
        names = [name for name, _ in self.database_sha256]
        if tuple(names) != tuple(sorted(set(names))):
            raise PlanError("database_sha256 must be sorted and unique")
        if any(not _SHA256.fullmatch(digest) for _, digest in self.database_sha256):
            raise PlanError("Repository database SHA-256 is invalid")
        policies = [policy.repository for policy in self.signature_policies]
        if tuple(policies) != tuple(sorted(set(policies))):
            raise PlanError("signature_policies must be sorted and unique")
        if not self.architecture or "\x00" in self.architecture:
            raise PlanError("Architecture fingerprint is invalid")
        if type(self.keyring_ready) is not bool:
            raise PlanError("keyring_ready must be boolean")

    def to_dict(self) -> dict[str, object]:
        return {
            "pacman_config_sha256": self.pacman_config_sha256,
            "repository_order": list(self.repository_order),
            "database_sha256": [list(item) for item in self.database_sha256],
            "architecture": self.architecture,
            "signature_policies": [item.to_dict() for item in self.signature_policies],
            "keyring_sha256": self.keyring_sha256,
            "keyring_ready": self.keyring_ready,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> StateFingerprint:
        item = _mapping(
            value,
            {
                "pacman_config_sha256",
                "repository_order",
                "database_sha256",
                "architecture",
                "signature_policies",
                "keyring_sha256",
                "keyring_ready",
            },
            field="state",
        )
        raw_policies = item["signature_policies"]
        if not isinstance(raw_policies, (list, tuple)) or any(
            not isinstance(policy, Mapping) for policy in raw_policies
        ):
            raise PlanError("signature_policies must be a list of objects")
        if type(item["keyring_ready"]) is not bool:
            raise PlanError("keyring_ready must be boolean")
        return cls(
            pacman_config_sha256=str(item["pacman_config_sha256"]),
            repository_order=_strings(item["repository_order"], field="repository_order"),
            database_sha256=_pairs(item["database_sha256"], field="database_sha256"),
            architecture=str(item["architecture"]),
            signature_policies=tuple(
                RepositorySignaturePolicy.from_mapping(policy)
                for policy in raw_policies
            ),
            keyring_sha256=str(item["keyring_sha256"]),
            keyring_ready=item["keyring_ready"],
        )


@dataclass(frozen=True, slots=True)
class SnapshotExpectation:
    policy: str
    ready: bool | None
    coverage: str
    reason: str

    def __post_init__(self) -> None:
        if self.policy not in SNAPSHOT_POLICIES:
            raise PlanError(f"Unsupported snapshot policy: {self.policy!r}")
        if self.ready is not None and type(self.ready) is not bool:
            raise PlanError("Snapshot readiness must be boolean or null")
        if not self.coverage or not self.reason:
            raise PlanError("Snapshot expectation needs coverage and reason")
        if self.policy == "off" and self.ready is not None:
            raise PlanError("Disabled snapshots must not claim readiness")

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> SnapshotExpectation:
        item = _mapping(
            value,
            {"policy", "ready", "coverage", "reason"},
            field="snapshot",
        )
        ready = item["ready"]
        if ready is not None and type(ready) is not bool:
            raise PlanError("Snapshot readiness must be boolean or null")
        return cls(
            policy=str(item["policy"]),
            ready=ready,
            coverage=str(item["coverage"]),
            reason=str(item["reason"]),
        )


def _validate_target(target: str, *, qualified: bool) -> None:
    if qualified:
        if target.count("/") != 1:
            raise PlanError(f"Repository-qualified target required: {target!r}")
        repository, name = target.split("/", maxsplit=1)
        if not _REPOSITORY.fullmatch(repository) or not _PACKAGE.fullmatch(name):
            raise PlanError(f"Invalid package target: {target!r}")
        return
    if not _PACKAGE.fullmatch(target) or "/" in target:
        raise PlanError(f"Installed package name required: {target!r}")


@dataclass(frozen=True, slots=True)
class TransactionPlan:
    schema_version: int
    blackforge_version: str
    operation: str
    created_at: str
    requested: tuple[str, ...]
    requested_targets: tuple[str, ...]
    packages: tuple[PackageResolution, ...]
    installed_before: tuple[tuple[str, str], ...]
    state: StateFingerprint
    snapshot: SnapshotExpectation
    purge: bool
    stage_downloads: bool
    stage_cache_dir: str | None
    max_download_attempts: int
    apply_argv: tuple[str, ...]
    warnings: tuple[str, ...]
    digest: str

    def __post_init__(self) -> None:
        if self.schema_version != PLAN_SCHEMA_VERSION:
            raise PlanError(f"Unsupported plan schema: {self.schema_version!r}")
        if not _SEMVER.fullmatch(self.blackforge_version):
            raise PlanError("Plan BlackForge version is invalid")
        if self.operation not in OPERATIONS:
            raise PlanError(f"Unsupported plan operation: {self.operation!r}")
        if not self.created_at or len(self.created_at) > 64:
            raise PlanError("Plan created_at is invalid")
        _validate_sorted_unique(self.requested, field="requested")
        if len(self.requested_targets) != len(set(self.requested_targets)):
            raise PlanError("requested_targets must be unique")
        for value in self.requested:
            try:
                parse_source_qualified_reference(value)
            except RuntimeError as exc:
                raise PlanError(str(exc)) from exc
        if self.operation in {"install", "remove"} and not self.requested:
            raise PlanError(f"{self.operation} requires requested packages")
        if self.operation == "refresh" and (
            self.requested or self.requested_targets or self.packages
        ):
            raise PlanError("Repository refresh does not accept packages")
        if self.operation == "upgrade" and bool(self.requested) != bool(
            self.requested_targets
        ):
            raise PlanError("Selected upgrade references and targets disagree")
        for target in self.requested_targets:
            _validate_target(target, qualified=self.operation != "remove")
        if self.operation in {"install", "remove"} and len(self.requested) != len(
            self.requested_targets
        ):
            raise PlanError("Requested identities and targets disagree")
        package_targets = [package.target for package in self.packages]
        if len(package_targets) != len(set(package_targets)):
            raise PlanError("Resolved packages contain duplicate targets")
        installed_names = [name for name, _ in self.installed_before]
        if tuple(installed_names) != tuple(sorted(set(installed_names))):
            raise PlanError("installed_before must be sorted and unique")
        if self.purge and self.operation != "remove":
            raise PlanError("purge is valid only for remove plans")
        if self.stage_downloads and self.operation in {"remove", "refresh"}:
            raise PlanError("staging is unavailable for remove and refresh")
        if self.stage_downloads:
            if self.stage_cache_dir is None or not Path(self.stage_cache_dir).is_absolute():
                raise PlanError("Staged plans require an absolute cache directory")
        elif self.stage_cache_dir is not None:
            raise PlanError("Non-staged plans cannot bind a cache directory")
        if not 1 <= self.max_download_attempts <= 3:
            raise PlanError("Download attempts must be between 1 and 3")
        if self.operation in {"install", "upgrade"}:
            if not self.state.keyring_ready or not self.state.keyring_sha256:
                raise PlanError("A ready, fingerprinted package keyring is required")
            by_repo = {
                policy.repository: policy for policy in self.state.signature_policies
            }
            for repository in self.state.repository_order:
                policy = by_repo.get(repository)
                if (
                    policy is None
                    or not policy.package_required
                    or not policy.package_trusted_only
                    or any("trustall" in item.casefold() for item in policy.effective_siglevel)
                    or any("never" in item.casefold() for item in policy.effective_siglevel)
                ):
                    raise PlanError(
                        f"Repository {repository!r} lacks required trusted package signatures"
                    )
        self._validate_apply_argv()
        if self.digest and not _SHA256.fullmatch(self.digest):
            raise PlanError("Plan digest is invalid")

    def _validate_apply_argv(self) -> None:
        if self.operation == "refresh":
            expected = ("pacman", "-Sy", "--noconfirm")
        elif self.operation == "upgrade" and not self.requested_targets:
            expected = ("pacman", "-Su", "--noconfirm")
        elif self.operation in {"install", "upgrade"}:
            expected = (
                "pacman",
                "-S",
                "--needed",
                "--noconfirm",
                "--",
                *self.requested_targets,
            )
        else:
            expected = (
                "pacman",
                "-Rns" if self.purge else "-R",
                "--noconfirm",
                "--",
                *self.requested_targets,
            )
        if self.apply_argv != expected:
            raise PlanError(
                f"Plan apply argv does not match reviewed {self.operation} intent"
            )

    def to_dict(self) -> dict[str, object]:
        return transaction_plan_to_dict(self)

    @classmethod
    def from_dict(cls, value: object) -> TransactionPlan:
        return transaction_plan_from_dict(value)


class PlanBackend(Protocol):
    def resolve_references(
        self, references: Sequence[str]
    ) -> tuple[SourceQualifiedReference, ...]: ...

    def plan_evidence(
        self, operation: str, targets: Sequence[str], *, purge: bool = False
    ) -> dict[str, object]: ...

    def operation_targets(
        self,
        operation: str,
        references: Sequence[SourceQualifiedReference],
    ) -> tuple[str, ...]: ...

    def transaction_argv(
        self, operation: str, targets: Sequence[str], *, purge: bool = False
    ) -> tuple[str, ...]: ...

    def installed_packages(self) -> dict[str, str]: ...

    def state_fingerprint(self) -> dict[str, object]: ...

    def require_signature_policy(
        self,
        operation: str,
        references: Sequence[SourceQualifiedReference],
        state: StateFingerprint,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class PlanDrift:
    safe: bool
    changed_fields: tuple[str, ...]


def transaction_plan_to_dict(plan: TransactionPlan) -> dict[str, object]:
    return {
        "schema_version": plan.schema_version,
        "blackforge_version": plan.blackforge_version,
        "operation": plan.operation,
        "created_at": plan.created_at,
        "requested": list(plan.requested),
        "requested_targets": list(plan.requested_targets),
        "packages": [item.to_dict() for item in plan.packages],
        "installed_before": [list(item) for item in plan.installed_before],
        "state": plan.state.to_dict(),
        "snapshot": plan.snapshot.to_dict(),
        "purge": plan.purge,
        "stage_downloads": plan.stage_downloads,
        "stage_cache_dir": plan.stage_cache_dir,
        "max_download_attempts": plan.max_download_attempts,
        "apply_argv": list(plan.apply_argv),
        "warnings": list(plan.warnings),
        "digest": plan.digest,
    }


def transaction_plan_from_dict(value: object) -> TransactionPlan:
    fields = {
        "schema_version",
        "blackforge_version",
        "operation",
        "created_at",
        "requested",
        "requested_targets",
        "packages",
        "installed_before",
        "state",
        "snapshot",
        "purge",
        "stage_downloads",
        "stage_cache_dir",
        "max_download_attempts",
        "apply_argv",
        "warnings",
        "digest",
    }
    item = _mapping(value, fields, field="plan")
    raw_packages = item["packages"]
    if not isinstance(raw_packages, (list, tuple)) or any(
        not isinstance(package, Mapping) for package in raw_packages
    ):
        raise PlanError("packages must be a list of objects")
    if not isinstance(item["state"], Mapping) or not isinstance(
        item["snapshot"], Mapping
    ):
        raise PlanError("state and snapshot must be objects")
    for field in ("purge", "stage_downloads"):
        if type(item[field]) is not bool:
            raise PlanError(f"{field} must be boolean")
    if type(item["schema_version"]) is not int or type(
        item["max_download_attempts"]
    ) is not int:
        raise PlanError("Plan schema and attempt count must be integers")
    cache = item["stage_cache_dir"]
    if cache is not None and not isinstance(cache, str):
        raise PlanError("stage_cache_dir must be a string or null")
    plan = TransactionPlan(
        schema_version=item["schema_version"],
        blackforge_version=str(item["blackforge_version"]),
        operation=str(item["operation"]),
        created_at=str(item["created_at"]),
        requested=_strings(item["requested"], field="requested"),
        requested_targets=_strings(
            item["requested_targets"], field="requested_targets"
        ),
        packages=tuple(
            PackageResolution.from_mapping(package) for package in raw_packages
        ),
        installed_before=_pairs(item["installed_before"], field="installed_before"),
        state=StateFingerprint.from_mapping(item["state"]),
        snapshot=SnapshotExpectation.from_mapping(item["snapshot"]),
        purge=item["purge"],
        stage_downloads=item["stage_downloads"],
        stage_cache_dir=cache,
        max_download_attempts=item["max_download_attempts"],
        apply_argv=_strings(item["apply_argv"], field="apply_argv"),
        warnings=_strings(item["warnings"], field="warnings"),
        digest=str(item["digest"]),
    )
    if not plan.digest or plan.digest != plan_digest(plan):
        raise PlanError("Plan digest does not match its canonical payload")
    return plan


def canonical_plan_payload(plan: TransactionPlan) -> bytes:
    value = transaction_plan_to_dict(plan)
    value.pop("created_at")
    value.pop("digest")
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def plan_digest(plan: TransactionPlan) -> str:
    return hashlib.sha256(canonical_plan_payload(plan)).hexdigest()


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def build_plan_v2(
    operation: str,
    references: Sequence[str],
    backend: PlanBackend,
    snapshot: SnapshotExpectation,
    *,
    purge: bool = False,
    stage_downloads: bool = False,
    stage_cache_dir: str | None = None,
    max_download_attempts: int = 3,
    now: Callable[[], str] = utc_now,
) -> TransactionPlan:
    if references:
        identities = backend.resolve_references(references)
    elif operation in {"upgrade", "refresh"}:
        identities = ()
    else:
        identities = backend.resolve_references(references)
    targets = backend.operation_targets(operation, identities)
    raw = backend.plan_evidence(operation, targets, purge=purge)
    raw_packages = raw.get("packages", ())
    if not isinstance(raw_packages, (list, tuple)) or any(
        not isinstance(item, Mapping) for item in raw_packages
    ):
        raise PlanError("Backend package evidence must be a list of objects")
    installed = backend.installed_packages()
    packages = tuple(
        replace(
            PackageResolution.from_mapping(item),
            current_version=installed.get(str(item.get("name", "")), ""),
        )
        for item in raw_packages
    )
    state = StateFingerprint.from_mapping(backend.state_fingerprint())
    backend.require_signature_policy(operation, identities, state)
    candidate = TransactionPlan(
        schema_version=PLAN_SCHEMA_VERSION,
        blackforge_version=__version__,
        operation=operation,
        created_at=now(),
        requested=tuple(identity.identity for identity in identities),
        requested_targets=targets,
        packages=packages,
        installed_before=tuple(sorted(installed.items())),
        state=state,
        snapshot=snapshot,
        purge=purge,
        stage_downloads=stage_downloads,
        stage_cache_dir=stage_cache_dir,
        max_download_attempts=max_download_attempts,
        apply_argv=backend.transaction_argv(operation, targets, purge=purge),
        warnings=tuple(str(item) for item in raw.get("warnings", ())),
        digest="",
    )
    return replace(candidate, digest=plan_digest(candidate))


def compare_plans(confirmed: TransactionPlan, current: TransactionPlan) -> PlanDrift:
    changed: list[str] = []
    for field in (
        "schema_version",
        "blackforge_version",
        "operation",
        "requested",
        "requested_targets",
        "packages",
        "installed_before",
    ):
        if getattr(confirmed, field) != getattr(current, field):
            changed.append(field)
    for field in (
        "pacman_config_sha256",
        "repository_order",
        "database_sha256",
        "architecture",
        "signature_policies",
        "keyring_sha256",
        "keyring_ready",
    ):
        if getattr(confirmed.state, field) != getattr(current.state, field):
            changed.append(f"state.{field}")
    for field in ("policy", "ready", "coverage", "reason"):
        if getattr(confirmed.snapshot, field) != getattr(current.snapshot, field):
            changed.append(f"snapshot.{field}")
    for field in (
        "purge",
        "stage_downloads",
        "stage_cache_dir",
        "max_download_attempts",
        "apply_argv",
        "warnings",
    ):
        if getattr(confirmed, field) != getattr(current, field):
            changed.append(field)
    return PlanDrift(safe=not changed, changed_fields=tuple(changed))


def revalidate_plan(
    confirmed: TransactionPlan,
    backend: PlanBackend,
    *,
    runner: object | None = None,
) -> tuple[TransactionPlan, PlanDrift]:
    from .snapshots import assess_snapshot

    assessment = assess_snapshot(confirmed.snapshot.policy, runner=runner)
    snapshot = SnapshotExpectation(
        policy=assessment.policy,
        ready=assessment.ready,
        coverage=assessment.coverage,
        reason=assessment.reason,
    )
    current = build_plan_v2(
        confirmed.operation,
        confirmed.requested,
        backend,
        snapshot,
        purge=confirmed.purge,
        stage_downloads=confirmed.stage_downloads,
        stage_cache_dir=confirmed.stage_cache_dir,
        max_download_attempts=confirmed.max_download_attempts,
    )
    return current, compare_plans(confirmed, current)

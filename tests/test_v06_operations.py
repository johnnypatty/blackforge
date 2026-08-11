from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import pytest

from blackforge.backend import CommandResult
from blackforge.catalog import bundled_catalog
from blackforge.operations import (
    OperationError,
    OperationOptions,
    execute_operation,
    open_state_lock_fd,
    prepare_operation,
    resolve_stage_cache_dir,
)
from blackforge.plan_v2 import RepositorySignaturePolicy, StateFingerprint
from blackforge.sources import InstallReferenceResolver, bundled_arch_catalog
from blackforge.transactions import TransactionJournal


def _state() -> StateFingerprint:
    return StateFingerprint(
        pacman_config_sha256="a" * 64,
        repository_order=("extra",),
        database_sha256=(("extra", "b" * 64),),
        architecture="x86_64",
        signature_policies=(
            RepositorySignaturePolicy(
                "extra",
                True,
                True,
                False,
                ("Required", "TrustedOnly"),
            ),
        ),
        keyring_sha256="c" * 64,
        keyring_ready=True,
    )


def test_default_staging_uses_pacmans_sandbox_ready_cache() -> None:
    assert resolve_stage_cache_dir(None).as_posix().endswith(
        "/var/cache/pacman/pkg"
    )


class _Backend:
    def __init__(
        self,
        *,
        drift: bool = False,
        stage_failure: str = "",
        staged_download_size: int | None = None,
    ) -> None:
        self.resolver = InstallReferenceResolver(
            bundled_catalog(), bundled_arch_catalog()
        )
        self.drift = drift
        self.stage_failure = stage_failure
        self.staged_download_size = staged_download_size
        self.staged = False
        self.evidence_calls = 0
        self.apply_calls: list[tuple[str, tuple[str, ...], bool]] = []
        self.stage_calls: list[tuple[tuple[str, ...], Path]] = []
        self.installed: dict[str, str] = {}

    def resolve_references(self, references):
        return self.resolver.resolve_many(references)

    def operation_targets(self, operation, references):
        if operation == "remove":
            return tuple(reference.name for reference in references)
        if operation in {"refresh", "upgrade"} and not references:
            return ()
        return tuple(reference.package_target for reference in references)

    def plan_evidence(self, operation, targets, *, purge=False):
        self.evidence_calls += 1
        if operation in {"refresh", "remove"}:
            return {"packages": [], "warnings": []}
        version = "8.0-1" if self.drift and self.evidence_calls > 1 else "7.99-3"
        packages = []
        for target in targets:
            repository, name = target.split("/", maxsplit=1)
            packages.append(
                {
                    "reference": f"arch:{repository}/{name}",
                    "target": target,
                    "name": name,
                    "repository": repository,
                    "current_version": "",
                    "target_version": version,
                    "architecture": "x86_64",
                    "dependencies": [],
                    "conflicts": [],
                    "replaces": [],
                    "removes": [],
                    "download_size_bytes": (
                        self.staged_download_size
                        if self.staged and self.staged_download_size is not None
                        else 1
                    ),
                    "installed_size_bytes": None,
                    "filename": f"{name}-{version}-x86_64.pkg.tar.zst",
                    "sha256": "d" * 64,
                    "signature": "trusted",
                }
            )
        return {"packages": packages, "warnings": []}

    def installed_packages(self):
        return dict(self.installed)

    def state_fingerprint(self):
        return _state().to_dict()

    def require_signature_policy(self, operation, references, state):
        return None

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

    def stage(self, targets, cache_dir):
        self.stage_calls.append((tuple(targets), cache_dir))
        if self.stage_failure:
            return CommandResult(
                ["pacman", "-Sw"],
                1,
                stderr=self.stage_failure,
            )
        self.staged = True
        return CommandResult(["pacman", "-Sw"], 0)

    def apply_transaction(self, operation, targets, *, purge=False):
        self.apply_calls.append((operation, tuple(targets), purge))
        if operation == "install":
            self.installed[targets[0].split("/", maxsplit=1)[-1]] = "7.99-3"
        elif operation == "remove":
            for target in targets:
                self.installed.pop(target, None)
        return CommandResult(["sudo", *self.transaction_argv(operation, targets, purge=purge)], 0)


class _Lock:
    def __init__(self) -> None:
        self.entries = 0

    @contextmanager
    def hold(self, _owner):
        self.entries += 1
        yield


def test_dry_run_never_opens_lock_or_writes_journal(tmp_path: Path):
    backend = _Backend()
    options = OperationOptions(dry_run=True)
    plan = prepare_operation("install", ["arch:extra/nmap"], backend, options)
    lock = _Lock()
    journal = TransactionJournal(tmp_path / "transactions.json")

    result = execute_operation(
        plan,
        backend,
        journal,
        options,
        confirmer=lambda _prompt: True,
        state_lock=lock,
    )

    assert result.status == "preview"
    assert lock.entries == 0
    assert not journal.path.exists()
    assert backend.apply_calls == []


def test_execute_operation_revalidates_before_backend_mutation(tmp_path: Path):
    backend = _Backend(drift=True)
    options = OperationOptions()
    confirmed = prepare_operation(
        "install", ["arch:extra/nmap"], backend, options
    )
    journal = TransactionJournal(tmp_path / "transactions.json")

    result = execute_operation(
        confirmed,
        backend,
        journal,
        options,
        confirmer=lambda _prompt: True,
        state_lock=_Lock(),
    )

    assert result.status == "drifted"
    assert backend.apply_calls == []
    assert not journal.path.exists()


def test_successful_operation_records_all_durable_phases(tmp_path: Path):
    backend = _Backend()
    options = OperationOptions(assume_yes=True)
    confirmed = prepare_operation(
        "install", ["arch:extra/nmap"], backend, options
    )
    journal = TransactionJournal(tmp_path / "transactions.json")

    result = execute_operation(
        confirmed,
        backend,
        journal,
        options,
        confirmer=lambda _prompt: pytest.fail("--yes prompted"),
        state_lock=_Lock(),
    )

    assert result.status == "completed"
    assert result.record is not None
    assert result.record.phase == "completed"
    assert result.record.actual_changes[0].name == "nmap"
    assert backend.apply_calls == [("install", ("extra/nmap",), False)]


def test_download_failure_never_enters_applying(tmp_path: Path):
    backend = _Backend(stage_failure="invalid or corrupted package signature")
    cache = tmp_path / "cache"
    options = OperationOptions(
        assume_yes=True,
        stage_downloads=True,
        cache_dir=cache,
    )
    confirmed = prepare_operation(
        "install", ["arch:extra/nmap"], backend, options
    )
    journal = TransactionJournal(tmp_path / "transactions.json")

    result = execute_operation(
        confirmed,
        backend,
        journal,
        options,
        confirmer=lambda _prompt: True,
        state_lock=_Lock(),
    )

    assert result.record is not None
    assert result.record.phase == "failed"
    assert backend.apply_calls == []


def test_only_preapply_network_download_is_retried(tmp_path: Path):
    backend = _Backend()
    attempts = iter(
        [
            CommandResult(
                ["pacman", "-Sw"],
                1,
                stderr="failed retrieving file: network is unreachable",
            ),
            CommandResult(["pacman", "-Sw"], 0),
        ]
    )
    backend.stage = lambda _targets, _cache: next(attempts)
    options = OperationOptions(
        assume_yes=True,
        stage_downloads=True,
        cache_dir=tmp_path / "cache",
        max_download_attempts=2,
    )
    confirmed = prepare_operation(
        "install", ["arch:extra/nmap"], backend, options
    )

    result = execute_operation(
        confirmed,
        backend,
        TransactionJournal(tmp_path / "transactions.json"),
        options,
        confirmer=lambda _prompt: True,
        state_lock=_Lock(),
    )

    assert result.status == "completed"
    assert result.record is not None
    assert result.record.attempt == 2


def test_staged_cache_size_drop_does_not_create_false_plan_drift(
    tmp_path: Path,
) -> None:
    backend = _Backend(staged_download_size=0)
    options = OperationOptions(
        assume_yes=True,
        stage_downloads=True,
        cache_dir=tmp_path / "cache",
    )
    confirmed = prepare_operation(
        "install", ["arch:extra/nmap"], backend, options
    )

    result = execute_operation(
        confirmed,
        backend,
        TransactionJournal(tmp_path / "transactions.json"),
        options,
        confirmer=lambda _prompt: True,
        state_lock=_Lock(),
    )

    assert result.status == "completed"
    assert backend.apply_calls == [("install", ("extra/nmap",), False)]


def test_staged_download_size_growth_remains_plan_drift(tmp_path: Path) -> None:
    backend = _Backend(staged_download_size=2)
    options = OperationOptions(
        assume_yes=True,
        stage_downloads=True,
        cache_dir=tmp_path / "cache",
    )
    confirmed = prepare_operation(
        "install", ["arch:extra/nmap"], backend, options
    )

    result = execute_operation(
        confirmed,
        backend,
        TransactionJournal(tmp_path / "transactions.json"),
        options,
        confirmer=lambda _prompt: True,
        state_lock=_Lock(),
    )

    assert result.status == "drifted"
    assert backend.apply_calls == []


def test_execution_options_must_match_digest_bound_plan(tmp_path: Path):
    backend = _Backend()
    confirmed = prepare_operation(
        "install",
        ["arch:extra/nmap"],
        backend,
        OperationOptions(),
    )

    with pytest.raises(OperationError, match="options"):
        execute_operation(
            confirmed,
            backend,
            TransactionJournal(tmp_path / "transactions.json"),
            OperationOptions(stage_downloads=True, cache_dir=tmp_path / "cache"),
            confirmer=lambda _prompt: True,
            state_lock=_Lock(),
        )


def test_state_lock_open_fails_when_system_lock_is_not_provisioned(tmp_path: Path):
    with pytest.raises(OperationError, match="setup repair|provisioned"):
        open_state_lock_fd(tmp_path / "missing.lock")

"""Single confirmed, revalidated, journaled package-operation pipeline."""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TypeAlias

from .backend import BackendError, PacmanBackend
from .plan_v2 import (
    PlanDrift,
    SnapshotExpectation,
    StateFingerprint,
    TransactionPlan,
    build_plan_v2,
    compare_plans,
    revalidate_plan,
)
from .snapshots import SnapshotError, apply_snapshot, assess_snapshot
from .transactions import (
    TransactionJournal,
    TransactionRecord,
    TransactionResult,
    classify_retry,
)

Confirmer: TypeAlias = Callable[[str], bool]
DEFAULT_STATE_LOCK = Path("/run/lock/blackforge/transaction.lock")
MAX_LOCK_OWNER_BYTES = 4096


class OperationError(RuntimeError):
    pass


class StateLockBusy(OperationError):
    def __init__(self, owner: dict[str, object] | None) -> None:
        self.owner = owner
        detail = f"; current owner: {owner}" if owner else ""
        super().__init__(f"Another package operation holds the BlackForge lock{detail}")


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@dataclass(frozen=True, slots=True)
class OperationOptions:
    dry_run: bool = False
    assume_yes: bool = False
    stage_downloads: bool = False
    cache_dir: Path | None = None
    snapshot_policy: str = "off"
    purge: bool = False
    max_download_attempts: int = 3
    state_lock_path: Path = DEFAULT_STATE_LOCK

    def __post_init__(self) -> None:
        for field in ("dry_run", "assume_yes", "stage_downloads", "purge"):
            if type(getattr(self, field)) is not bool:
                raise OperationError(f"{field} must be boolean")
        if self.snapshot_policy not in {"off", "optional", "required"}:
            raise OperationError("Snapshot policy must be off, optional, or required")
        if not 1 <= self.max_download_attempts <= 3:
            raise OperationError("Download attempts must be between 1 and 3")
        if self.cache_dir is not None and not isinstance(self.cache_dir, Path):
            raise OperationError("cache_dir must be a pathlib.Path or null")
        if (
            self.state_lock_path != DEFAULT_STATE_LOCK
            and not self.state_lock_path.is_absolute()
        ):
            raise OperationError("The package-state lock path must be absolute")


@dataclass(frozen=True, slots=True)
class LockOwner:
    pid: int
    started_at: str
    operation: str
    plan_digest: str

    def to_dict(self) -> dict[str, object]:
        return {
            "pid": self.pid,
            "started_at": self.started_at,
            "operation": self.operation,
            "plan_digest": self.plan_digest,
        }


def open_state_lock_fd(path: Path) -> int:
    if path.is_symlink():
        raise OperationError("The provisioned package-state lock cannot be a symlink")
    flags = os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError as exc:
        raise OperationError(
            "The system package-state lock is not provisioned; run "
            "`blackforge setup repair` first"
        ) from exc
    except OSError as exc:
        raise OperationError(f"Unable to open the provisioned package-state lock: {exc}") from exc
    try:
        details = os.fstat(descriptor)
        if not stat.S_ISREG(details.st_mode):
            raise OperationError("The package-state lock must be a regular file")
        if details.st_size > MAX_LOCK_OWNER_BYTES:
            raise OperationError("The package-state lock owner metadata is oversized")
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def read_lock_owner(descriptor: int) -> dict[str, object] | None:
    os.lseek(descriptor, 0, os.SEEK_SET)
    raw = os.read(descriptor, MAX_LOCK_OWNER_BYTES + 1)
    if len(raw) > MAX_LOCK_OWNER_BYTES:
        raise OperationError("The package-state lock owner metadata is oversized")
    if not raw.strip(b"\0 \r\n\t"):
        return None
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OperationError("The package-state lock owner metadata is malformed") from exc
    if not isinstance(value, dict):
        raise OperationError("The package-state lock owner metadata is malformed")
    return value


def write_lock_owner(descriptor: int, owner: LockOwner) -> None:
    payload = json.dumps(
        owner.to_dict(),
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(payload) > MAX_LOCK_OWNER_BYTES:
        raise OperationError("The package-state lock owner metadata is oversized")
    os.lseek(descriptor, 0, os.SEEK_SET)
    os.ftruncate(descriptor, 0)
    os.write(descriptor, payload)
    os.fsync(descriptor)


def _lock_nonblocking(descriptor: int) -> None:
    if os.name == "posix":
        import fcntl

        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    import msvcrt

    os.lseek(descriptor, 0, os.SEEK_SET)
    msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)


def _unlock(descriptor: int) -> None:
    if os.name == "posix":
        import fcntl

        fcntl.flock(descriptor, fcntl.LOCK_UN)
        return
    import msvcrt

    os.lseek(descriptor, 0, os.SEEK_SET)
    msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)


class PackageStateLock:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def hold(self, owner: LockOwner) -> Iterator[None]:
        descriptor = open_state_lock_fd(self.path)
        locked = False
        try:
            try:
                _lock_nonblocking(descriptor)
                locked = True
            except (BlockingIOError, PermissionError, OSError) as exc:
                try:
                    current = read_lock_owner(descriptor)
                except OperationError:
                    current = None
                raise StateLockBusy(current) from exc
            write_lock_owner(descriptor, owner)
            yield
        finally:
            try:
                if locked:
                    _unlock(descriptor)
            finally:
                os.close(descriptor)


@dataclass(frozen=True, slots=True)
class OperationResult:
    status: str
    plan: TransactionPlan
    current_plan: TransactionPlan | None = None
    record: TransactionRecord | None = None
    drift: PlanDrift | None = None

    @classmethod
    def preview(cls, plan: TransactionPlan) -> OperationResult:
        return cls(status="preview", plan=plan)

    @classmethod
    def cancelled(cls, plan: TransactionPlan) -> OperationResult:
        return cls(status="cancelled", plan=plan)

    @classmethod
    def drifted(
        cls,
        plan: TransactionPlan,
        current: TransactionPlan,
        drift: PlanDrift,
        record: TransactionRecord | None = None,
    ) -> OperationResult:
        return cls(
            status="drifted",
            plan=plan,
            current_plan=current,
            record=record,
            drift=drift,
        )

    @classmethod
    def from_record(
        cls,
        plan: TransactionPlan,
        record: TransactionRecord,
    ) -> OperationResult:
        return cls(status=record.phase, plan=plan, record=record)


@dataclass(frozen=True, slots=True)
class StageOutcome:
    record: TransactionRecord
    succeeded: bool


def _reject_symlink_components(path: Path) -> None:
    cursor = path
    while True:
        if cursor.is_symlink():
            raise OperationError("The staging cache path cannot contain symlinks")
        if cursor.parent == cursor:
            return
        cursor = cursor.parent


def resolve_stage_cache_dir(cache_dir: Path | None) -> Path:
    if cache_dir is None:
        candidate = Path("/var/cache/pacman/pkg")
    else:
        candidate = cache_dir
    absolute = candidate.absolute()
    if not absolute.is_absolute():
        raise OperationError("The staging cache directory must be absolute")
    _reject_symlink_components(absolute)
    if absolute.exists() and not absolute.is_dir():
        raise OperationError("The staging cache path must be a directory")
    return absolute


def prepare_operation(
    operation: str,
    references: Sequence[str],
    backend: PacmanBackend,
    options: OperationOptions,
) -> TransactionPlan:
    assessment = assess_snapshot(options.snapshot_policy)
    expectation = SnapshotExpectation(
        policy=assessment.policy,
        ready=assessment.ready,
        coverage=assessment.coverage,
        reason=assessment.reason,
    )
    cache = (
        str(resolve_stage_cache_dir(options.cache_dir))
        if options.stage_downloads
        else None
    )
    try:
        return build_plan_v2(
            operation,
            references,
            backend,
            expectation,
            purge=options.purge,
            stage_downloads=options.stage_downloads,
            stage_cache_dir=cache,
            max_download_attempts=options.max_download_attempts,
        )
    except (BackendError, RuntimeError) as exc:
        if isinstance(exc, OperationError):
            raise
        raise OperationError(str(exc)) from exc


def render_confirmation(plan: TransactionPlan) -> str:
    target = "the system" if not plan.requested_targets else ", ".join(plan.requested)
    return (
        f"Apply reviewed {plan.operation} plan {plan.digest[:12]} for {target}? "
        "Pacman will run noninteractively after this decision."
    )


def require_matching_plan_options(
    plan: TransactionPlan,
    options: OperationOptions,
) -> None:
    cache = (
        str(resolve_stage_cache_dir(options.cache_dir))
        if options.stage_downloads
        else None
    )
    actual = (
        options.snapshot_policy,
        options.purge,
        options.stage_downloads,
        cache,
        options.max_download_attempts,
    )
    expected = (
        plan.snapshot.policy,
        plan.purge,
        plan.stage_downloads,
        plan.stage_cache_dir,
        plan.max_download_attempts,
    )
    if actual != expected:
        raise OperationError("Execution options do not match the digest-bound plan options")


def stage_with_bounded_retry(
    confirmed: TransactionPlan,
    backend: PacmanBackend,
    journal: TransactionJournal,
    record: TransactionRecord,
) -> StageOutcome:
    if not confirmed.stage_downloads or confirmed.stage_cache_dir is None:
        raise OperationError("The confirmed plan does not permit download staging")
    record = journal.transition(record.transaction_id, "downloading")
    while True:
        try:
            command = backend.stage(
                confirmed.requested_targets,
                Path(confirmed.stage_cache_dir),
            )
            if command.returncode == 0:
                return StageOutcome(record, True)
            error = command.stderr.strip() or command.stdout.strip() or (
                f"pacman download exited with status {command.returncode}"
            )
            executed = tuple(command.args)
            returncode = command.returncode
        except BackendError as exc:
            error = str(exc)
            executed = ()
            returncode = None
        decision = classify_retry(
            error,
            attempt=record.attempt,
            max_attempts=record.max_attempts,
        )
        if not decision.retryable:
            record = journal.fail_before_apply(
                record.transaction_id,
                error=error,
                retryable=False,
                retry_category=decision.category,
            )
            return StageOutcome(record, False)
        result = TransactionResult(
            executed_argv=executed,
            returncode=returncode,
            error=error,
            retryable=True,
            retry_category=decision.category,
        )
        record = journal.transition(
            record.transaction_id,
            "downloading",
            attempt=record.attempt + 1,
            result=result,
        )


def _compare_after_staging(
    confirmed: TransactionPlan,
    current: TransactionPlan,
) -> PlanDrift:
    normalized_packages = []
    for expected, observed in zip(
        confirmed.packages,
        current.packages,
        strict=False,
    ):
        expected_size = expected.download_size_bytes
        observed_size = observed.download_size_bytes
        if (
            expected_size is not None
            and observed_size is not None
            and observed_size <= expected_size
        ):
            observed = replace(
                observed,
                download_size_bytes=expected_size,
            )
        normalized_packages.append(observed)
    normalized = replace(current, packages=tuple(normalized_packages))
    return compare_plans(confirmed, normalized)


def execute_operation(
    confirmed: TransactionPlan,
    backend: PacmanBackend,
    journal: TransactionJournal,
    options: OperationOptions,
    *,
    confirmer: Confirmer,
    state_lock: PackageStateLock | None = None,
) -> OperationResult:
    if options.dry_run:
        return OperationResult.preview(confirmed)
    require_matching_plan_options(confirmed, options)
    if not options.assume_yes and not confirmer(render_confirmation(confirmed)):
        return OperationResult.cancelled(confirmed)
    lock = state_lock or PackageStateLock(options.state_lock_path)
    owner = LockOwner(
        pid=os.getpid(),
        started_at=utc_now(),
        operation=confirmed.operation,
        plan_digest=confirmed.digest,
    )
    with lock.hold(owner):
        return _execute_locked(confirmed, backend, journal, options)


def _execute_locked(
    confirmed: TransactionPlan,
    backend: PacmanBackend,
    journal: TransactionJournal,
    options: OperationOptions,
) -> OperationResult:
    current, drift = revalidate_plan(confirmed, backend)
    if not drift.safe:
        return OperationResult.drifted(confirmed, current, drift)
    assessment = assess_snapshot(options.snapshot_policy)
    record = journal.begin_plan(
        confirmed,
        assessment,
        max_attempts=confirmed.max_download_attempts,
    )
    try:
        outcome = apply_snapshot(
            assessment,
            f"BlackForge {confirmed.operation} {confirmed.digest[:12]}",
        )
    except SnapshotError as exc:
        record = journal.fail_before_apply(record.transaction_id, error=str(exc))
        return OperationResult.from_record(confirmed, record)
    record = journal.record_snapshot(record.transaction_id, outcome)
    if confirmed.stage_downloads:
        staged = stage_with_bounded_retry(confirmed, backend, journal, record)
        record = staged.record
        if not staged.succeeded:
            return OperationResult.from_record(confirmed, record)
    current, drift = revalidate_plan(confirmed, backend)
    if confirmed.stage_downloads:
        drift = _compare_after_staging(confirmed, current)
    if not drift.safe:
        record = journal.fail_before_apply(
            record.transaction_id,
            error="Plan changed after confirmation",
        )
        return OperationResult.drifted(confirmed, current, drift, record)
    normalized_argv = backend.transaction_argv(
        confirmed.operation,
        confirmed.requested_targets,
        purge=confirmed.purge,
    )
    if normalized_argv != confirmed.apply_argv:
        record = journal.fail_before_apply(
            record.transaction_id,
            error="Apply command changed after confirmation",
        )
        return OperationResult.from_record(confirmed, record)
    record = journal.transition(
        record.transaction_id,
        "ready",
        result=TransactionResult.empty()
        if record.result.retryable
        else record.result,
    )
    record = journal.transition(record.transaction_id, "applying")
    try:
        command = backend.apply_transaction(
            confirmed.operation,
            confirmed.requested_targets,
            purge=confirmed.purge,
        )
    except BaseException as exc:
        result = TransactionResult((), None, str(exc) or exc.__class__.__name__, False, None)
        record = journal.transition(
            record.transaction_id,
            "needs-review",
            result=result,
        )
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        return OperationResult.from_record(confirmed, record)
    result = TransactionResult.from_command(command)
    record = journal.transition(
        record.transaction_id,
        "finalizing",
        result=result,
    )
    try:
        installed_after = backend.installed_packages()
        state_after = StateFingerprint.from_mapping(backend.state_fingerprint())
    except (BackendError, RuntimeError) as exc:
        failure = replace(result, error=str(exc) or exc.__class__.__name__)
        record = journal.transition(
            record.transaction_id,
            "needs-review",
            result=failure,
        )
        return OperationResult.from_record(confirmed, record)
    record = journal.finalize(
        record.transaction_id,
        installed_after=installed_after.items(),
        state_after=state_after,
        result=result,
    )
    return OperationResult.from_record(confirmed, record)

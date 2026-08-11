from __future__ import annotations

import errno
import http.client
import json
import re
import socket
import ssl
import urllib.error
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

from .backend import CommandResult
from .environment import EnvironmentFileError, PackageRef
from .history import default_state_dir
from .plan_v2 import StateFingerprint, TransactionPlan
from .snapshots import SnapshotAssessment, SnapshotOutcome
from .state_lock import StateLockError, exclusive_state_lock
from .storage import atomic_write_json_durable

TRANSACTION_SCHEMA_VERSION = 2
MAX_TRANSACTIONS = 10_000
MAX_ATTEMPTS = 10
MAX_TRANSACTION_PACKAGES = 10_000
MAX_TRANSACTION_FILE_BYTES = 32 * 1024 * 1024
TRANSACTION_PHASES = frozenset(
    {
        "prepared",
        "downloading",
        "ready",
        "applying",
        "finalizing",
        "completed",
        "diverged",
        "needs-review",
        "failed",
    }
)
TERMINAL_PHASES = frozenset({"completed", "diverged", "needs-review", "failed"})
TRANSACTION_ACTIONS = frozenset(
    {
        "environment-import",
        "install",
        "refresh",
        "remove",
        "self-update",
        "setup",
        "sync",
        "undo",
        "upgrade",
    }
)
PACKAGE_ACTIONS = frozenset(
    {"environment-import", "install", "remove", "undo", "upgrade"}
)
RETRY_CATEGORIES = frozenset({"download", "network"})
ALLOWED_PHASE_EDGES = frozenset(
    {
        ("prepared", "downloading"),
        ("prepared", "ready"),
        ("prepared", "failed"),
        ("downloading", "downloading"),
        ("downloading", "ready"),
        ("downloading", "failed"),
        ("ready", "applying"),
        ("ready", "failed"),
        ("applying", "finalizing"),
        ("applying", "needs-review"),
        ("finalizing", "completed"),
        ("finalizing", "diverged"),
        ("finalizing", "needs-review"),
        ("finalizing", "failed"),
    }
)

_SECURITY_OR_LOCAL_FAILURES = (
    "certificate verify failed",
    "dependency",
    "disk space",
    "file conflicts",
    "invalid or corrupted package",
    "keyring",
    "not authorized",
    "permission denied",
    "signature",
    "target not found",
    "unknown trust",
)
_NETWORK_FAILURES = (
    "connection refused",
    "connection reset",
    "connection timed out",
    "could not connect",
    "could not resolve host",
    "host is unreachable",
    "name or service not known",
    "network is unreachable",
    "operation timed out",
    "temporary failure in name resolution",
)
_DOWNLOAD_FAILURES = (
    "download timed out",
    "failed retrieving file",
    "failed to download",
    "failed to retrieve",
    "operation too slow",
    "partial file",
    "transfer closed with",
    "unexpected eof while downloading",
)
_NETWORK_ERRNOS = frozenset(
    value
    for value in (
        getattr(errno, "ECONNABORTED", None),
        getattr(errno, "ECONNREFUSED", None),
        getattr(errno, "ECONNRESET", None),
        getattr(errno, "EHOSTDOWN", None),
        getattr(errno, "EHOSTUNREACH", None),
        getattr(errno, "ENETDOWN", None),
        getattr(errno, "ENETRESET", None),
        getattr(errno, "ENETUNREACH", None),
        getattr(errno, "ETIMEDOUT", None),
    )
    if value is not None
)


class TransactionError(RuntimeError):
    pass


def default_journal_path() -> Path:
    return default_state_dir() / "transactions.json"


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _validate_timestamp(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 64:
        raise TransactionError(f"{field} must be a timezone-aware ISO-8601 timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise TransactionError(
            f"{field} must be a timezone-aware ISO-8601 timestamp"
        ) from exc
    if parsed.tzinfo is None:
        raise TransactionError(f"{field} must include a timezone")
    return value


def _validate_transaction_id(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", value
    ):
        raise TransactionError("transaction_id contains unsafe characters")
    return value


def _validate_action(value: object) -> str:
    if not isinstance(value, str) or value not in TRANSACTION_ACTIONS:
        choices = ", ".join(sorted(TRANSACTION_ACTIONS))
        raise TransactionError(f"Transaction action must be one of: {choices}")
    return value


def _clean_error(error: BaseException | str) -> str:
    if isinstance(error, BaseException):
        text = str(error) or error.__class__.__name__
    elif isinstance(error, str):
        text = error
    else:
        raise TransactionError("Transaction failure must be an exception or string")
    text = "".join(
        character if character in "\n\t" or 32 <= ord(character) < 127 else " "
        for character in text
    ).strip()
    return (text or "unspecified failure")[:4096]


def _coerce_packages(packages: Iterable[PackageRef | str]) -> tuple[PackageRef, ...]:
    result: list[PackageRef] = []
    seen: set[str] = set()
    for value in packages:
        try:
            ref = value if isinstance(value, PackageRef) else PackageRef.parse(value)
        except EnvironmentFileError as exc:
            raise TransactionError(f"Invalid transaction package: {exc}") from exc
        if ref.qualified in seen:
            raise TransactionError(
                f"Duplicate transaction package reference: {ref.qualified}"
            )
        seen.add(ref.qualified)
        result.append(ref)
    return tuple(result)


def _retry_category(error: BaseException | str) -> str | None:
    text = _clean_error(error).casefold()
    if any(marker in text for marker in _SECURITY_OR_LOCAL_FAILURES):
        return None
    if isinstance(error, (urllib.error.ContentTooShortError, http.client.IncompleteRead)):
        return "download"
    if isinstance(error, (ssl.CertificateError, ssl.SSLCertVerificationError)):
        return None
    if isinstance(error, urllib.error.URLError):
        reason = error.reason
        if isinstance(reason, (ssl.CertificateError, ssl.SSLCertVerificationError)):
            return None
        if isinstance(reason, (TimeoutError, ConnectionError, socket.gaierror)):
            return "network"
        if isinstance(reason, OSError) and reason.errno in _NETWORK_ERRNOS:
            return "network"
    if isinstance(error, (TimeoutError, ConnectionError, socket.gaierror)):
        return "network"
    if isinstance(error, OSError) and error.errno in _NETWORK_ERRNOS:
        return "network"
    if any(marker in text for marker in _DOWNLOAD_FAILURES):
        return "download"
    if any(marker in text for marker in _NETWORK_FAILURES):
        return "network"
    return None


@dataclass(frozen=True, slots=True)
class RetryDecision:
    retryable: bool
    category: str | None
    attempt: int
    max_attempts: int
    remaining_attempts: int
    reason: str

    def to_dict(self) -> dict[str, object]:
        return {
            "retryable": self.retryable,
            "category": self.category,
            "attempt": self.attempt,
            "max_attempts": self.max_attempts,
            "remaining_attempts": self.remaining_attempts,
            "reason": self.reason,
        }


def classify_retry(
    error: BaseException | str,
    *,
    attempt: int,
    max_attempts: int = 3,
) -> RetryDecision:
    if not isinstance(attempt, int) or attempt < 1:
        raise TransactionError("attempt must be at least 1")
    if (
        not isinstance(max_attempts, int)
        or max_attempts < 1
        or max_attempts > MAX_ATTEMPTS
    ):
        raise TransactionError(f"max_attempts must be between 1 and {MAX_ATTEMPTS}")
    if attempt > max_attempts:
        raise TransactionError("attempt cannot exceed max_attempts")
    category = _retry_category(error)
    remaining = max_attempts - attempt
    if category is None:
        return RetryDecision(
            False,
            None,
            attempt,
            max_attempts,
            remaining,
            "Only recognized network or download failures are retryable.",
        )
    if remaining == 0:
        return RetryDecision(
            False,
            category,
            attempt,
            max_attempts,
            0,
            "The bounded retry limit has been reached.",
        )
    return RetryDecision(
        True,
        category,
        attempt,
        max_attempts,
        remaining,
        f"Recognized transient {category} failure.",
    )


@dataclass(frozen=True, slots=True)
class TransactionResult:
    executed_argv: tuple[str, ...]
    returncode: int | None
    error: str | None
    retryable: bool
    retry_category: str | None

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or "\x00" in value for value in self.executed_argv):
            raise TransactionError("Executed argv contains invalid values")
        if self.returncode is not None and type(self.returncode) is not int:
            raise TransactionError("Transaction return code must be an integer or null")
        if self.error is not None and (
            not isinstance(self.error, str) or not self.error or len(self.error) > 4096
        ):
            raise TransactionError("Transaction error is invalid")
        if self.retry_category is not None and self.retry_category not in RETRY_CATEGORIES:
            raise TransactionError("Invalid retry category")
        if self.retryable and self.retry_category is None:
            raise TransactionError("Retryable results require a retry category")

    @classmethod
    def empty(cls) -> TransactionResult:
        return cls((), None, None, False, None)

    @classmethod
    def from_command(cls, result: CommandResult) -> TransactionResult:
        return cls(
            executed_argv=tuple(result.args),
            returncode=result.returncode,
            error=result.stderr.strip() or None,
            retryable=False,
            retry_category=None,
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "executed_argv": list(self.executed_argv),
            "returncode": self.returncode,
            "error": self.error,
            "retryable": self.retryable,
            "retry_category": self.retry_category,
        }

    @classmethod
    def from_dict(cls, value: object) -> TransactionResult:
        item = _exact_mapping(
            value,
            {"executed_argv", "returncode", "error", "retryable", "retry_category"},
            field="result",
        )
        argv = item["executed_argv"]
        if not isinstance(argv, list) or any(not isinstance(arg, str) for arg in argv):
            raise TransactionError("result.executed_argv must be a list of strings")
        if type(item["retryable"]) is not bool:
            raise TransactionError("result.retryable must be boolean")
        returncode = item["returncode"]
        if returncode is not None and type(returncode) is not int:
            raise TransactionError("result.returncode must be an integer or null")
        error = item["error"]
        category = item["retry_category"]
        if error is not None and not isinstance(error, str):
            raise TransactionError("result.error must be a string or null")
        if category is not None and not isinstance(category, str):
            raise TransactionError("result.retry_category must be a string or null")
        return cls(tuple(argv), returncode, error, item["retryable"], category)


@dataclass(frozen=True, slots=True)
class PackageChange:
    name: str
    before_version: str | None
    after_version: str | None
    action: str
    relation: str

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[A-Za-z0-9@._+][A-Za-z0-9@._+-]*", self.name):
            raise TransactionError(f"Invalid changed package name: {self.name!r}")
        if self.action not in {"installed", "removed", "upgraded", "downgraded"}:
            raise TransactionError(f"Invalid package change action: {self.action!r}")
        if self.relation not in {
            "requested",
            "dependency",
            "replacement",
            "removal",
            "unexpected",
        }:
            raise TransactionError(f"Invalid package change relation: {self.relation!r}")

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "before_version": self.before_version,
            "after_version": self.after_version,
            "action": self.action,
            "relation": self.relation,
        }

    @classmethod
    def from_dict(cls, value: object) -> PackageChange:
        item = _exact_mapping(
            value,
            {"name", "before_version", "after_version", "action", "relation"},
            field="actual_changes[]",
        )
        before = item["before_version"]
        after = item["after_version"]
        if before is not None and not isinstance(before, str):
            raise TransactionError("before_version must be a string or null")
        if after is not None and not isinstance(after, str):
            raise TransactionError("after_version must be a string or null")
        return cls(str(item["name"]), before, after, str(item["action"]), str(item["relation"]))


def _exact_mapping(
    value: object,
    fields: set[str],
    *,
    field: str,
) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise TransactionError(f"{field} must be an object")
    if set(value) != fields:
        raise TransactionError(f"{field} has an invalid shape")
    return value


def _string_pairs(value: object, *, field: str) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, list):
        raise TransactionError(f"{field} must be a list")
    result: list[tuple[str, str]] = []
    for item in value:
        if (
            not isinstance(item, list)
            or len(item) != 2
            or any(not isinstance(part, str) for part in item)
        ):
            raise TransactionError(f"{field} must contain string pairs")
        result.append((item[0], item[1]))
    return tuple(result)


def _legacy_package_ref(identity: str) -> PackageRef:
    if identity.startswith("arch:") and "/" in identity:
        return PackageRef("arch", identity.rsplit("/", maxsplit=1)[-1])
    return PackageRef.parse(identity)


@dataclass(frozen=True, slots=True)
class TransactionRecord:
    transaction_id: str
    phase: str
    plan: TransactionPlan | None
    operation: str
    requested: tuple[str, ...]
    resolved: tuple[str, ...]
    plan_digest: str
    reviewed_argv: tuple[str, ...]
    installed_before: tuple[tuple[str, str], ...]
    installed_after: tuple[tuple[str, str], ...]
    state_after: StateFingerprint | None
    actual_changes: tuple[PackageChange, ...]
    snapshot: dict[str, object]
    result: TransactionResult
    created_at: str
    updated_at: str
    attempt: int
    max_attempts: int

    def __post_init__(self) -> None:
        _validate_transaction_id(self.transaction_id)
        _validate_action(self.operation)
        if self.phase not in TRANSACTION_PHASES:
            raise TransactionError(f"Invalid transaction phase: {self.phase!r}")
        if len(self.requested) > MAX_TRANSACTION_PACKAGES:
            raise TransactionError("Transaction contains too many package references")
        if len(self.requested) != len(set(self.requested)):
            raise TransactionError("Transaction contains duplicate package references")
        _validate_timestamp(self.created_at, "created_at")
        _validate_timestamp(self.updated_at, "updated_at")
        if not 1 <= self.attempt <= self.max_attempts <= MAX_ATTEMPTS:
            raise TransactionError("Invalid bounded-attempt metadata")
        for field, values in (
            ("installed_before", self.installed_before),
            ("installed_after", self.installed_after),
        ):
            names = [name for name, _ in values]
            if tuple(names) != tuple(sorted(set(names))):
                raise TransactionError(f"{field} must be sorted and unique")
        if self.plan is not None:
            if self.plan_digest != self.plan.digest:
                raise TransactionError("Transaction plan digest does not match")
            if self.reviewed_argv != self.plan.apply_argv:
                raise TransactionError("Reviewed argv does not match the transaction plan")
        if self.result.retryable:
            if self.phase not in {"downloading", "failed"}:
                raise TransactionError("Retryable evidence is invalid for this phase")
            if self.phase == "failed" and self.attempt >= self.max_attempts:
                raise TransactionError("Retryable evidence exceeded its attempt bound")
        json.dumps(self.snapshot, sort_keys=True)

    @property
    def action(self) -> str:
        return self.operation

    @property
    def status(self) -> str:
        if self.phase in {"prepared", "downloading", "ready", "applying", "finalizing"}:
            return "pending"
        return self.phase

    @property
    def packages(self) -> tuple[PackageRef, ...]:
        return tuple(_legacy_package_ref(item) for item in self.requested)

    @property
    def completed_packages(self) -> tuple[PackageRef, ...]:
        values = self.snapshot.get("legacy_completed_packages", [])
        if not isinstance(values, list):
            return ()
        return tuple(_legacy_package_ref(str(item)) for item in values)

    @property
    def error(self) -> str | None:
        return self.result.error

    @property
    def retryable(self) -> bool:
        return self.result.retryable

    @property
    def retry_category(self) -> str | None:
        return self.result.retry_category

    def to_dict(self) -> dict[str, object]:
        return {
            "transaction_id": self.transaction_id,
            "phase": self.phase,
            "plan": self.plan.to_dict() if self.plan else None,
            "operation": self.operation,
            "requested": list(self.requested),
            "resolved": list(self.resolved),
            "plan_digest": self.plan_digest,
            "reviewed_argv": list(self.reviewed_argv),
            "installed_before": [list(item) for item in self.installed_before],
            "installed_after": [list(item) for item in self.installed_after],
            "state_after": self.state_after.to_dict() if self.state_after else None,
            "actual_changes": [item.to_dict() for item in self.actual_changes],
            "snapshot": self.snapshot,
            "result": self.result.to_dict(),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "attempt": self.attempt,
            "max_attempts": self.max_attempts,
        }

    @classmethod
    def from_dict(cls, value: object, *, index: int) -> TransactionRecord:
        fields = {
            "transaction_id",
            "phase",
            "plan",
            "operation",
            "requested",
            "resolved",
            "plan_digest",
            "reviewed_argv",
            "installed_before",
            "installed_after",
            "state_after",
            "actual_changes",
            "snapshot",
            "result",
            "created_at",
            "updated_at",
            "attempt",
            "max_attempts",
        }
        item = _exact_mapping(value, fields, field=f"transaction[{index}]")
        for field in ("requested", "resolved", "reviewed_argv"):
            if not isinstance(item[field], list) or any(
                not isinstance(entry, str) for entry in item[field]
            ):
                raise TransactionError(f"transaction[{index}].{field} must be strings")
        raw_changes = item["actual_changes"]
        if not isinstance(raw_changes, list):
            raise TransactionError("actual_changes must be a list")
        raw_plan = item["plan"]
        raw_state = item["state_after"]
        raw_snapshot = item["snapshot"]
        if not isinstance(raw_snapshot, dict):
            raise TransactionError("snapshot must be an object")
        if type(item["attempt"]) is not int or type(item["max_attempts"]) is not int:
            raise TransactionError("attempt fields must be integers")
        return cls(
            transaction_id=_validate_transaction_id(item["transaction_id"]),
            phase=str(item["phase"]),
            plan=TransactionPlan.from_dict(raw_plan) if raw_plan is not None else None,
            operation=_validate_action(item["operation"]),
            requested=tuple(item["requested"]),
            resolved=tuple(item["resolved"]),
            plan_digest=str(item["plan_digest"]),
            reviewed_argv=tuple(item["reviewed_argv"]),
            installed_before=_string_pairs(item["installed_before"], field="installed_before"),
            installed_after=_string_pairs(item["installed_after"], field="installed_after"),
            state_after=StateFingerprint.from_mapping(raw_state)
            if isinstance(raw_state, Mapping)
            else None,
            actual_changes=tuple(PackageChange.from_dict(change) for change in raw_changes),
            snapshot=dict(raw_snapshot),
            result=TransactionResult.from_dict(item["result"]),
            created_at=_validate_timestamp(item["created_at"], "created_at"),
            updated_at=_validate_timestamp(item["updated_at"], "updated_at"),
            attempt=item["attempt"],
            max_attempts=item["max_attempts"],
        )


@dataclass(frozen=True, slots=True)
class ResumeMetadata:
    transaction_id: str
    can_resume: bool
    attempt: int
    next_attempt: int | None
    max_attempts: int
    retry_category: str | None
    completed_packages: tuple[PackageRef, ...]
    remaining_packages: tuple[PackageRef, ...]
    reason: str

    def to_dict(self) -> dict[str, object]:
        return {
            "transaction_id": self.transaction_id,
            "can_resume": self.can_resume,
            "attempt": self.attempt,
            "next_attempt": self.next_attempt,
            "max_attempts": self.max_attempts,
            "retry_category": self.retry_category,
            "completed_packages": [ref.qualified for ref in self.completed_packages],
            "remaining_packages": [ref.qualified for ref in self.remaining_packages],
            "reason": self.reason,
        }


def _resume_metadata(record: TransactionRecord) -> ResumeMetadata:
    completed = {ref.qualified for ref in record.completed_packages}
    remaining = tuple(
        ref for ref in record.packages if ref.qualified not in completed
    )
    can_resume = (
        record.phase == "failed"
        and record.retryable
        and record.attempt < record.max_attempts
        and bool(remaining)
    )
    if can_resume:
        reason = (
            f"Retry the remaining {len(remaining)} package(s) after a recognized "
            f"{record.retry_category} failure."
        )
    elif record.phase != "failed":
        reason = "Only failed transactions can be resumed."
    elif not remaining:
        reason = "No packages remain to resume."
    elif record.attempt >= record.max_attempts:
        reason = "The bounded retry limit has been reached."
    else:
        reason = "The failure is not a recognized network/download failure."
    return ResumeMetadata(
        record.transaction_id,
        can_resume,
        record.attempt,
        record.attempt + 1 if can_resume else None,
        record.max_attempts,
        record.retry_category,
        record.completed_packages,
        remaining,
        reason,
    )


def require_allowed_phase_edge(before: str, after: str) -> None:
    if (before, after) not in ALLOWED_PHASE_EDGES:
        raise TransactionError(f"Invalid transaction phase transition: {before} -> {after}")


def _requested_names(record: TransactionRecord) -> set[str]:
    return {ref.name for ref in record.packages}


def package_changes(
    record: TransactionRecord,
    installed_after: Iterable[tuple[str, str]],
) -> tuple[PackageChange, ...]:
    before = dict(record.installed_before)
    after = dict(installed_after)
    requested = _requested_names(record)
    resolved = {package.name for package in record.plan.packages} if record.plan else set()
    replacement = (
        {
            name
            for package in record.plan.packages
            for name in (*package.replaces, *package.removes)
        }
        if record.plan
        else set()
    )
    changes: list[PackageChange] = []
    for name in sorted(set(before) | set(after)):
        old = before.get(name)
        new = after.get(name)
        if old == new:
            continue
        if old is None:
            action = "installed"
        elif new is None:
            action = "removed"
        else:
            action = "upgraded" if new > old else "downgraded"
        if name in requested:
            relation = "requested"
        elif name in replacement:
            relation = "replacement"
        elif name in resolved:
            relation = "dependency"
        elif new is None and record.operation == "remove":
            relation = "removal"
        else:
            relation = "unexpected"
        changes.append(PackageChange(name, old, new, action, relation))
    return tuple(changes)


def _expected_after(record: TransactionRecord) -> dict[str, str]:
    expected = dict(record.installed_before)
    if record.operation == "refresh":
        return expected
    if record.operation == "remove":
        for name in record.plan.requested_targets if record.plan else ():
            expected.pop(name, None)
        return expected
    if record.plan:
        for package in record.plan.packages:
            if package.target_version:
                expected[package.name] = package.target_version
            for name in package.removes:
                expected.pop(name, None)
    return expected


def classify_final_phase(
    record: TransactionRecord,
    installed_after: tuple[tuple[str, str], ...],
    result: TransactionResult,
) -> str:
    changed = dict(record.installed_before) != dict(installed_after)
    if result.returncode != 0:
        return "needs-review" if changed else "failed"
    return "completed" if _expected_after(record) == dict(installed_after) else "diverged"


def _migrate_v1_record(value: object, *, index: int) -> TransactionRecord:
    fields = {
        "transaction_id",
        "action",
        "status",
        "packages",
        "completed_packages",
        "created_at",
        "updated_at",
        "attempt",
        "max_attempts",
        "error",
        "retryable",
        "retry_category",
    }
    item = _exact_mapping(value, fields, field=f"legacy transaction[{index}]")
    packages = item["packages"]
    completed = item["completed_packages"]
    if not isinstance(packages, list) or not isinstance(completed, list):
        raise TransactionError("Legacy transaction package fields must be lists")
    refs = _coerce_packages(packages)
    completed_refs = _coerce_packages(completed)
    status = str(item["status"])
    if status == "pending":
        phase = "needs-review"
    elif status in {"completed", "failed"}:
        phase = status
    else:
        raise TransactionError("Legacy transaction status is invalid")
    error = item["error"]
    category = item["retry_category"]
    retryable = item["retryable"]
    if error is not None and not isinstance(error, str):
        raise TransactionError("Legacy transaction error must be a string or null")
    if type(retryable) is not bool:
        raise TransactionError("Legacy transaction retryable must be boolean")
    if category is not None and not isinstance(category, str):
        raise TransactionError("Legacy retry category must be a string or null")
    return TransactionRecord(
        transaction_id=_validate_transaction_id(item["transaction_id"]),
        phase=phase,
        plan=None,
        operation=_validate_action(item["action"]),
        requested=tuple(ref.qualified for ref in refs),
        resolved=(),
        plan_digest="",
        reviewed_argv=(),
        installed_before=(),
        installed_after=(),
        state_after=None,
        actual_changes=(),
        snapshot={
            "legacy_completed_packages": [ref.qualified for ref in completed_refs]
        },
        result=TransactionResult((), None, error, retryable, category),
        created_at=_validate_timestamp(item["created_at"], "created_at"),
        updated_at=_validate_timestamp(item["updated_at"], "updated_at"),
        attempt=int(item["attempt"]),
        max_attempts=int(item["max_attempts"]),
    )


class TransactionJournal:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_journal_path()

    def records(self) -> tuple[TransactionRecord, ...]:
        if not self.path.exists():
            return ()
        try:
            if self.path.stat().st_size > MAX_TRANSACTION_FILE_BYTES:
                raise TransactionError("Transaction journal exceeds its safety size limit")
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except TransactionError:
            raise
        except (OSError, json.JSONDecodeError) as exc:
            raise TransactionError(
                f"Unable to read transaction journal {self.path}: {exc}"
            ) from exc
        if not isinstance(value, dict) or set(value) != {"schema_version", "transactions"}:
            raise TransactionError("Transaction journal root has an invalid shape")
        raw_records = value["transactions"]
        if not isinstance(raw_records, list):
            raise TransactionError("Transaction journal entries must be a list")
        if len(raw_records) > MAX_TRANSACTIONS:
            raise TransactionError("Transaction journal exceeds its entry limit")
        schema = value["schema_version"]
        if schema == 1:
            records = tuple(
                _migrate_v1_record(item, index=index)
                for index, item in enumerate(raw_records)
            )
        elif schema == TRANSACTION_SCHEMA_VERSION:
            records = tuple(
                TransactionRecord.from_dict(item, index=index)
                for index, item in enumerate(raw_records)
            )
        else:
            raise TransactionError(f"Unsupported transaction schema: {schema!r}")
        identifiers = [record.transaction_id for record in records]
        if len(identifiers) != len(set(identifiers)):
            raise TransactionError("Transaction journal contains duplicate identifiers")
        return records

    def _write(self, records: Iterable[TransactionRecord]) -> None:
        try:
            atomic_write_json_durable(
                self.path,
                {
                    "schema_version": TRANSACTION_SCHEMA_VERSION,
                    "transactions": [record.to_dict() for record in records],
                },
            )
        except OSError as exc:
            raise TransactionError(
                f"Unable to save transaction journal {self.path}: {exc}"
            ) from exc

    def get(self, transaction_id: str) -> TransactionRecord:
        identifier = _validate_transaction_id(transaction_id)
        for record in self.records():
            if record.transaction_id == identifier:
                return record
        raise TransactionError(f"Unknown transaction: {identifier}")

    def _append_record(self, record: TransactionRecord) -> TransactionRecord:
        try:
            with exclusive_state_lock(self.path):
                records = list(self.records())
                if len(records) >= MAX_TRANSACTIONS:
                    raise TransactionError("Transaction journal reached its entry limit")
                if any(item.transaction_id == record.transaction_id for item in records):
                    raise TransactionError(
                        f"Duplicate transaction identifier: {record.transaction_id}"
                    )
                records.append(record)
                self._write(records)
                return record
        except StateLockError as exc:
            raise TransactionError(str(exc)) from exc

    def _transition(
        self,
        transaction_id: str,
        transition: Callable[[TransactionRecord], TransactionRecord],
    ) -> TransactionRecord:
        identifier = _validate_transaction_id(transaction_id)
        try:
            with exclusive_state_lock(self.path):
                records = list(self.records())
                for index, record in enumerate(records):
                    if record.transaction_id != identifier:
                        continue
                    updated = transition(record)
                    if updated.transaction_id != identifier:
                        raise TransactionError("Transaction identity cannot change")
                    records[index] = updated
                    self._write(records)
                    return updated
                raise TransactionError(f"Unknown transaction: {identifier}")
        except StateLockError as exc:
            raise TransactionError(str(exc)) from exc

    def begin_plan(
        self,
        plan: TransactionPlan,
        snapshot: SnapshotAssessment,
        *,
        max_attempts: int,
    ) -> TransactionRecord:
        if max_attempts != plan.max_download_attempts:
            raise TransactionError("Journal attempt bound must match the transaction plan")
        timestamp = _now()
        record = TransactionRecord(
            transaction_id=str(uuid.uuid4()),
            phase="prepared",
            plan=plan,
            operation=plan.operation,
            requested=plan.requested,
            resolved=tuple(package.target for package in plan.packages),
            plan_digest=plan.digest,
            reviewed_argv=plan.apply_argv,
            installed_before=plan.installed_before,
            installed_after=(),
            state_after=None,
            actual_changes=(),
            snapshot=snapshot.to_dict(),
            result=TransactionResult.empty(),
            created_at=timestamp,
            updated_at=timestamp,
            attempt=1,
            max_attempts=max_attempts,
        )
        return self._append_record(record)

    def transition(
        self,
        transaction_id: str,
        phase: str,
        **updates: object,
    ) -> TransactionRecord:
        allowed_updates = {"result", "attempt", "snapshot"}
        if set(updates) - allowed_updates:
            raise TransactionError("Transaction transition contains unsupported updates")

        def apply(record: TransactionRecord) -> TransactionRecord:
            require_allowed_phase_edge(record.phase, phase)
            return replace(record, phase=phase, updated_at=_now(), **updates)

        return self._transition(transaction_id, apply)

    def record_snapshot(
        self,
        transaction_id: str,
        outcome: SnapshotOutcome,
    ) -> TransactionRecord:
        def apply(record: TransactionRecord) -> TransactionRecord:
            if record.phase != "prepared":
                raise TransactionError("Snapshot outcome can update only prepared records")
            return replace(record, snapshot=outcome.to_dict(), updated_at=_now())

        return self._transition(transaction_id, apply)

    def fail_before_apply(
        self,
        transaction_id: str,
        *,
        error: BaseException | str,
        retryable: bool = False,
        retry_category: str | None = None,
    ) -> TransactionRecord:
        def apply(record: TransactionRecord) -> TransactionRecord:
            if record.phase not in {"prepared", "downloading", "ready"}:
                raise TransactionError("Only a pre-apply transaction may fail safely")
            require_allowed_phase_edge(record.phase, "failed")
            result = TransactionResult(
                record.result.executed_argv,
                record.result.returncode,
                _clean_error(error),
                retryable,
                retry_category,
            )
            return replace(record, phase="failed", result=result, updated_at=_now())

        return self._transition(transaction_id, apply)

    def finalize(
        self,
        transaction_id: str,
        *,
        installed_after: Iterable[tuple[str, str]],
        state_after: StateFingerprint,
        result: TransactionResult,
    ) -> TransactionRecord:
        after = tuple(sorted(installed_after))

        def apply(record: TransactionRecord) -> TransactionRecord:
            phase = classify_final_phase(record, after, result)
            require_allowed_phase_edge(record.phase, phase)
            return replace(
                record,
                phase=phase,
                installed_after=after,
                state_after=state_after,
                actual_changes=package_changes(record, after),
                result=result,
                updated_at=_now(),
            )

        return self._transition(transaction_id, apply)

    def reconcile(
        self,
        transaction_id: str,
        *,
        installed_packages: Mapping[str, str],
    ) -> TransactionRecord:
        after = tuple(sorted((str(name), str(version)) for name, version in installed_packages.items()))

        def apply(record: TransactionRecord) -> TransactionRecord:
            if record.phase in TERMINAL_PHASES:
                return record
            changed = dict(record.installed_before) != dict(after)
            if record.phase in {"prepared", "downloading", "ready"}:
                phase = "needs-review" if changed else "failed"
            elif record.phase == "applying":
                phase = "needs-review"
            elif record.result.returncode == 0:
                phase = (
                    "completed"
                    if _expected_after(record) == dict(after)
                    else "diverged"
                )
            else:
                phase = "needs-review" if changed else "failed"
            result = replace(record.result, retryable=False, retry_category=None)
            if phase == "failed" and result.error is None:
                result = replace(result, error="Interrupted before a verified completion")
            return replace(
                record,
                phase=phase,
                installed_after=after,
                actual_changes=package_changes(record, after),
                result=result,
                updated_at=_now(),
            )

        return self._transition(transaction_id, apply)

    # v0.5 compatibility adapters. New package operations use begin_plan.
    def begin(
        self,
        action: str,
        packages: Iterable[PackageRef | str] = (),
        *,
        max_attempts: int = 3,
        transaction_id: str | None = None,
    ) -> TransactionRecord:
        operation = _validate_action(action)
        refs = _coerce_packages(packages)
        if operation in PACKAGE_ACTIONS and not refs:
            raise TransactionError(f"Transaction action {operation!r} requires packages")
        classify_retry("not retryable", attempt=1, max_attempts=max_attempts)
        timestamp = _now()
        return self._append_record(
            TransactionRecord(
                transaction_id=_validate_transaction_id(
                    transaction_id or str(uuid.uuid4())
                ),
                phase="prepared",
                plan=None,
                operation=operation,
                requested=tuple(ref.qualified for ref in refs),
                resolved=(),
                plan_digest="",
                reviewed_argv=(),
                installed_before=(),
                installed_after=(),
                state_after=None,
                actual_changes=(),
                snapshot={"legacy_completed_packages": []},
                result=TransactionResult.empty(),
                created_at=timestamp,
                updated_at=timestamp,
                attempt=1,
                max_attempts=max_attempts,
            )
        )

    def mark_completed(self, transaction_id: str) -> TransactionRecord:
        def apply(record: TransactionRecord) -> TransactionRecord:
            if record.status != "pending":
                raise TransactionError(
                    f"Cannot complete transaction in {record.status!r} state"
                )
            snapshot = dict(record.snapshot)
            snapshot["legacy_completed_packages"] = list(record.requested)
            return replace(
                record,
                phase="completed",
                snapshot=snapshot,
                updated_at=_now(),
            )

        return self._transition(transaction_id, apply)

    def mark_failed(
        self,
        transaction_id: str,
        error: BaseException | str,
        *,
        completed_packages: Iterable[PackageRef | str] = (),
    ) -> TransactionRecord:
        additions = _coerce_packages(completed_packages)

        def apply(record: TransactionRecord) -> TransactionRecord:
            if record.status != "pending":
                raise TransactionError(
                    f"Cannot fail transaction in {record.status!r} state"
                )
            allowed = {ref.qualified for ref in record.packages}
            if any(ref.qualified not in allowed for ref in additions):
                raise TransactionError("Completed package references must belong to transaction")
            existing = {ref.qualified for ref in record.completed_packages}
            existing.update(ref.qualified for ref in additions)
            completed = [
                ref.qualified for ref in record.packages if ref.qualified in existing
            ]
            decision = classify_retry(
                error,
                attempt=record.attempt,
                max_attempts=record.max_attempts,
            )
            result = TransactionResult(
                (),
                None,
                _clean_error(error),
                decision.retryable and len(completed) < len(record.packages),
                decision.category,
            )
            snapshot = dict(record.snapshot)
            snapshot["legacy_completed_packages"] = completed
            return replace(
                record,
                phase="failed",
                snapshot=snapshot,
                result=result,
                updated_at=_now(),
            )

        return self._transition(transaction_id, apply)

    def resume_metadata(self, transaction_id: str) -> ResumeMetadata:
        return _resume_metadata(self.get(transaction_id))

    def resume(self, transaction_id: str) -> TransactionRecord:
        def apply(record: TransactionRecord) -> TransactionRecord:
            metadata = _resume_metadata(record)
            if not metadata.can_resume:
                raise TransactionError(metadata.reason)
            return replace(
                record,
                phase="prepared",
                result=TransactionResult.empty(),
                attempt=record.attempt + 1,
                updated_at=_now(),
            )

        return self._transition(transaction_id, apply)

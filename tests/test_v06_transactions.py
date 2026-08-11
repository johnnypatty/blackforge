from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from blackforge.plan_v2 import (
    PackageResolution,
    RepositorySignaturePolicy,
    SnapshotExpectation,
    StateFingerprint,
    TransactionPlan,
    plan_digest,
)
from blackforge.snapshots import SnapshotAssessment, SnapshotOutcome
from blackforge.transactions import (
    TransactionError,
    TransactionJournal,
    TransactionResult,
)


def _state(database_digest: str = "b" * 64) -> StateFingerprint:
    return StateFingerprint(
        pacman_config_sha256="a" * 64,
        repository_order=("extra",),
        database_sha256=(("extra", database_digest),),
        architecture="x86_64",
        signature_policies=(
            RepositorySignaturePolicy(
                repository="extra",
                package_required=True,
                package_trusted_only=True,
                database_required=False,
                effective_siglevel=("Required", "TrustedOnly"),
            ),
        ),
        keyring_sha256="c" * 64,
        keyring_ready=True,
    )


def _plan() -> TransactionPlan:
    candidate = TransactionPlan(
        schema_version=2,
        blackforge_version="0.6.0",
        operation="install",
        created_at="2026-08-11T00:00:00Z",
        requested=("arch:extra/nmap",),
        requested_targets=("extra/nmap",),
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
                sha256="d" * 64,
                signature="trusted",
            ),
        ),
        installed_before=(),
        state=_state(),
        snapshot=SnapshotExpectation("off", None, "none", "disabled"),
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
        ),
        warnings=(),
        digest="",
    )
    return replace(candidate, digest=plan_digest(candidate))


def _assessment() -> SnapshotAssessment:
    return SnapshotAssessment("off", None, True, "none", "disabled")


def test_transaction_v2_accepts_only_declared_phase_edges(tmp_path: Path):
    journal = TransactionJournal(tmp_path / "transactions.json")
    record = journal.begin_plan(_plan(), _assessment(), max_attempts=3)
    assert record.phase == "prepared"
    record = journal.record_snapshot(
        record.transaction_id,
        SnapshotOutcome("off", "disabled", "none", "disabled"),
    )
    record = journal.transition(record.transaction_id, "ready")
    record = journal.transition(record.transaction_id, "applying")
    result = TransactionResult(
        executed_argv=("sudo", "pacman", "-S", "--noconfirm"),
        returncode=0,
        error=None,
        retryable=False,
        retry_category=None,
    )
    record = journal.transition(
        record.transaction_id,
        "finalizing",
        result=result,
    )
    record = journal.finalize(
        record.transaction_id,
        installed_after=(("nmap", "7.99-3"),),
        state_after=_state(),
        result=result,
    )

    assert record.phase == "completed"
    assert record.actual_changes[0].relation == "requested"
    assert record.result.executed_argv[0] == "sudo"


def test_applying_cannot_transition_back_to_downloading(tmp_path: Path):
    journal = TransactionJournal(tmp_path / "transactions.json")
    record = journal.begin_plan(_plan(), _assessment(), max_attempts=3)
    journal.transition(record.transaction_id, "ready")
    journal.transition(record.transaction_id, "applying")

    with pytest.raises(TransactionError, match="transition"):
        journal.transition(record.transaction_id, "downloading")


def test_success_with_unexpected_package_change_is_diverged(tmp_path: Path):
    journal = TransactionJournal(tmp_path / "transactions.json")
    record = journal.begin_plan(_plan(), _assessment(), max_attempts=3)
    journal.transition(record.transaction_id, "ready")
    journal.transition(record.transaction_id, "applying")
    result = TransactionResult(("pacman",), 0, None, False, None)
    journal.transition(record.transaction_id, "finalizing", result=result)

    final = journal.finalize(
        record.transaction_id,
        installed_after=(("nmap", "7.99-3"), ("surprise", "1-1")),
        state_after=_state(),
        result=result,
    )

    assert final.phase == "diverged"
    assert {change.relation for change in final.actual_changes} == {
        "requested",
        "unexpected",
    }


@pytest.mark.parametrize(
    ("phase", "installed", "expected"),
    [
        ("prepared", {}, "failed"),
        ("downloading", {}, "failed"),
        ("ready", {"nmap": "7.99-3"}, "needs-review"),
        ("applying", {}, "needs-review"),
        ("finalizing", {}, "failed"),
    ],
)
def test_incomplete_phase_reconciles_without_blind_resume(
    tmp_path: Path,
    phase: str,
    installed: dict[str, str],
    expected: str,
):
    journal = TransactionJournal(tmp_path / f"{phase}.json")
    record = journal.begin_plan(_plan(), _assessment(), max_attempts=3)
    if phase == "downloading":
        record = journal.transition(record.transaction_id, "downloading")
    elif phase in {"ready", "applying", "finalizing"}:
        record = journal.transition(record.transaction_id, "ready")
        if phase in {"applying", "finalizing"}:
            record = journal.transition(record.transaction_id, "applying")
        if phase == "finalizing":
            record = journal.transition(
                record.transaction_id,
                "finalizing",
                result=TransactionResult(("pacman",), 1, "failed", False, None),
            )

    reconciled = journal.reconcile(
        record.transaction_id,
        installed_packages=installed,
    )

    assert reconciled.phase == expected
    assert reconciled.phase != "applying"
    assert reconciled.result.retryable is False


def test_v1_journal_is_read_without_rewrite(tmp_path: Path):
    path = tmp_path / "transactions.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "transactions": [
                    {
                        "transaction_id": "legacy-1",
                        "action": "install",
                        "status": "pending",
                        "packages": ["blackarch:amass"],
                        "completed_packages": [],
                        "created_at": "2026-08-01T00:00:00+00:00",
                        "updated_at": "2026-08-01T00:00:00+00:00",
                        "attempt": 1,
                        "max_attempts": 3,
                        "error": None,
                        "retryable": False,
                        "retry_category": None,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    before = path.read_bytes()

    record = TransactionJournal(path).records()[0]

    assert record.phase == "needs-review"
    assert record.plan is None
    assert path.read_bytes() == before

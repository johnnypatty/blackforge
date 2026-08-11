from __future__ import annotations

import pytest

from blackforge.backend import CommandResult
from blackforge.snapshots import (
    SnapshotAssessment,
    SnapshotError,
    apply_snapshot,
    assess_snapshot,
)


class _RecordingRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], dict[str, object]]] = []

    def run(self, args, **kwargs):
        self.calls.append((list(args), dict(kwargs)))
        return CommandResult(list(args), 1, stderr="unsupported")


@pytest.mark.parametrize("policy", ["off", "optional", "required"])
def test_snapshot_policy_is_explicit(policy: str):
    runner = _RecordingRunner()

    assessment = assess_snapshot(policy, runner=runner)

    assert assessment.policy == policy
    if policy == "off":
        assert runner.calls == []
        assert assessment.ready is None
    if policy == "required":
        assert assessment.may_apply is False


def test_required_snapshot_fails_before_mutation():
    runner = _RecordingRunner()
    assessment = SnapshotAssessment(
        policy="required",
        ready=False,
        may_apply=False,
        coverage="none",
        reason="Snapper is unavailable",
    )

    with pytest.raises(SnapshotError, match="required"):
        apply_snapshot(assessment, "required snapshot", runner=runner)

    assert runner.calls == []


def test_optional_unavailable_snapshot_is_recorded_as_skipped():
    assessment = SnapshotAssessment(
        policy="optional",
        ready=False,
        may_apply=True,
        coverage="none",
        reason="Snapper is unavailable",
    )

    outcome = apply_snapshot(assessment, "optional snapshot")

    assert outcome.outcome == "skipped"
    assert outcome.snapshot_id is None
    assert "unavailable" in outcome.reason


def test_successful_snapshot_records_the_exact_id(monkeypatch):
    assessment = SnapshotAssessment(
        policy="required",
        ready=True,
        may_apply=True,
        coverage="root filesystem and pacman database",
        reason="Snapper root configuration is ready",
    )
    monkeypatch.setattr(
        "blackforge.snapshots.create_snapshot",
        lambda *_args, **_kwargs: CommandResult(
            ["snapper", "create"], 0, stdout="42\n"
        ),
    )

    outcome = apply_snapshot(assessment, "before install")

    assert outcome.outcome == "created"
    assert outcome.snapshot_id == "42"

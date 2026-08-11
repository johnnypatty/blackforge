from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from scripts.check_transaction_safety import (
    REQUIRED_SCENARIOS,
    SafetyGateError,
    _native_environment,
    build_safety_report,
)


def _fake_scenarios() -> list[dict[str, object]]:
    return [
        {
            "id": scenario,
            "passed": True,
            "commands": [],
            "detail": "deterministic fixture",
        }
        for scenario in REQUIRED_SCENARIOS
    ]


def test_safety_report_requires_all_scenarios() -> None:
    report = build_safety_report(_fake_scenarios())

    assert [item["id"] for item in report["scenarios"]] == [
        "collision",
        "dependency",
        "download-failure",
        "drift",
        "install-remove",
        "interrupted-apply",
        "replacement",
        "lock-contention",
        "repository-refresh",
        "upgrade-recording",
    ]
    assert report["runtime_tools_executed"] is False
    assert report["passed"] is True


def test_safety_report_rejects_missing_failed_or_extra_scenarios() -> None:
    with pytest.raises(SafetyGateError, match="exact scenario order"):
        build_safety_report(_fake_scenarios()[:-1])
    failed = _fake_scenarios()
    failed[0] = {**failed[0], "passed": False}
    with pytest.raises(SafetyGateError, match="failed"):
        build_safety_report(failed)


def test_safety_report_surfaces_failed_command_evidence() -> None:
    failed = _fake_scenarios()
    failed[4] = {
        **failed[4],
        "passed": False,
        "commands": [
            {
                "argv": ["blackforge", "--yes", "install", "arch:extra/nmap"],
                "exit_code": 4,
                "stdout_tail": "",
                "stderr_tail": "signature policy rejected the transaction",
            }
        ],
    }

    with pytest.raises(
        SafetyGateError,
        match="signature policy rejected the transaction",
    ):
        build_safety_report(failed)


def test_native_safety_workflow_is_required_and_never_executes_tools() -> None:
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    section = workflow.split("  arch-transaction-safety:", maxsplit=1)[1]
    assert "scripts/check_transaction_safety.py" in section
    assert "systemd-tmpfiles --create" in section
    assert "nmap --version" not in section
    release_check = (root / "scripts/check_release.py").read_text(encoding="utf-8")
    assert "arch-transaction-safety" in release_check


def test_report_is_json_serializable() -> None:
    assert json.loads(json.dumps(build_safety_report(_fake_scenarios())))["passed"]


def test_native_scenarios_import_the_exact_checkout(tmp_path: Path) -> None:
    environment = _native_environment(tmp_path, {"PATH": "/usr/bin"})

    assert environment["PYTHONPATH"].split(os.pathsep)[0] == str(
        Path(__file__).resolve().parents[1] / "src"
    )
    assert environment["XDG_STATE_HOME"] == str(tmp_path / "state")

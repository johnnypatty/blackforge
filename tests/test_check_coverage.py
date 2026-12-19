from __future__ import annotations

import pytest

from scripts import check_coverage


def _report() -> dict[str, object]:
    return {
        "meta": {"branch_coverage": True},
        "files": {
            "src/blackforge/catalog_reconcile.py": {
                "summary": {
                    "num_statements": 10,
                    "covered_lines": 9,
                    "num_branches": 20,
                    "covered_branches": 17,
                }
            },
            "src/blackforge/catalog_updates.py": {
                "summary": {
                    "num_statements": 10,
                    "covered_lines": 10,
                    "num_branches": 0,
                    "covered_branches": 0,
                }
            },
        },
    }


def test_app_gate_requires_actual_app_measurement():
    with pytest.raises(check_coverage.CoverageCheckError, match="app_state"):
        check_coverage.check_coverage_report(_report(), app=True)


def test_coverage_gate_accepts_exact_thresholds_and_zero_branch_module() -> None:
    result = check_coverage.check_coverage_report(_report())
    assert result["catalog_reconcile.py"] == (90.0, 85.0)
    assert result["catalog_updates.py"] == (100.0, 100.0)


@pytest.mark.parametrize(
    ("field", "covered"),
    (("covered_lines", 8), ("covered_branches", 16)),
)
def test_coverage_gate_rejects_below_threshold(field: str, covered: int) -> None:
    report = _report()
    report["files"]["src/blackforge/catalog_reconcile.py"]["summary"][field] = covered
    with pytest.raises(check_coverage.CoverageCheckError, match="catalog_reconcile.py"):
        check_coverage.check_coverage_report(report)


@pytest.mark.parametrize(
    "change",
    (
        lambda report: report["meta"].update(branch_coverage=False),
        lambda report: report["files"].pop("src/blackforge/catalog_updates.py"),
        lambda report: report["files"]["src/blackforge/catalog_updates.py"]["summary"].update(num_statements=True),
        lambda report: report["files"]["src/blackforge/catalog_updates.py"]["summary"].update(covered_branches=1),
    ),
)
def test_coverage_gate_rejects_missing_or_malformed_measurements(change) -> None:
    report = _report()
    change(report)
    with pytest.raises(check_coverage.CoverageCheckError):
        check_coverage.check_coverage_report(report)

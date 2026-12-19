#!/usr/bin/env python3
"""Enforce measured statement and branch coverage for catalog safety modules."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

MODULES = ("catalog_reconcile.py", "catalog_updates.py")
MIN_STATEMENTS = 90.0
MIN_BRANCHES = 85.0


class CoverageCheckError(RuntimeError):
    pass


def _count(summary: object, key: str) -> int:
    if not isinstance(summary, dict):
        raise CoverageCheckError("Coverage file summary is missing or malformed")
    value = summary.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise CoverageCheckError(f"Invalid coverage count: {key}")
    return value


def check_coverage_report(report: object, *, app: bool = False) -> dict[str, tuple[float, float]]:
    if not isinstance(report, dict):
        raise CoverageCheckError("Coverage report must be a JSON object")
    meta = report.get("meta")
    if not isinstance(meta, dict) or meta.get("branch_coverage") is not True:
        raise CoverageCheckError("Coverage report must measure branches")
    files = report.get("files")
    if not isinstance(files, dict):
        raise CoverageCheckError("Coverage report has no files map")
    normalized = {str(path).replace("\\", "/"): value for path, value in files.items()}
    result: dict[str, tuple[float, float]] = {}
    modules = MODULES + (("app_state.py", "app_generations.py") if app else ())
    for module in modules:
        path = f"src/blackforge/{module}"
        entry = normalized.get(path)
        if not isinstance(entry, dict):
            raise CoverageCheckError(f"Missing coverage for {module}")
        summary = entry.get("summary")
        statements = _count(summary, "num_statements")
        covered_lines = _count(summary, "covered_lines")
        branches = _count(summary, "num_branches")
        covered_branches = _count(summary, "covered_branches")
        if not statements or covered_lines > statements or covered_branches > branches:
            raise CoverageCheckError(f"Malformed coverage counts for {module}")
        statement_percent = covered_lines * 100 / statements
        branch_percent = covered_branches * 100 / branches if branches else 100.0
        if statement_percent < MIN_STATEMENTS or branch_percent < MIN_BRANCHES:
            raise CoverageCheckError(
                f"{module}: statements {statement_percent:.1f}% (minimum 90%), "
                f"branches {branch_percent:.1f}% (minimum 85%)"
            )
        result[module] = (statement_percent, branch_percent)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="coverage.py JSON report")
    parser.add_argument("--app", action="store_true", help="also enforce lifecycle coverage")
    args = parser.parse_args(argv)
    result = check_coverage_report(json.loads(args.report.read_text(encoding="utf-8")), app=args.app)
    for module, (statements, branches) in result.items():
        print(f"{module}: statements {statements:.1f}%, branches {branches:.1f}%")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (CoverageCheckError, OSError, ValueError) as exc:
        print(f"coverage gate: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

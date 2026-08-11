#!/usr/bin/env python3
"""Run BlackForge's fail-closed transaction scenarios on disposable Arch Linux."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REQUIRED_SCENARIOS = (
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
)
ALLOWED_EXECUTABLES = frozenset({"blackforge", "pacman", "python"})


class SafetyGateError(RuntimeError):
    pass


def build_safety_report(
    scenarios: Iterable[Mapping[str, object]],
) -> dict[str, object]:
    values = [dict(item) for item in scenarios]
    if tuple(str(item.get("id", "")) for item in values) != REQUIRED_SCENARIOS:
        raise SafetyGateError("Safety report must use the exact scenario order")
    for item in values:
        if item.get("passed") is not True:
            commands = item.get("commands")
            command_values = commands if isinstance(commands, list) else []
            failure = next(
                (
                    command
                    for command in command_values
                    if isinstance(command, Mapping)
                    and command.get("exit_code") != 0
                ),
                None,
            )
            detail = ""
            if isinstance(failure, Mapping):
                argv = failure.get("argv")
                output = failure.get("stderr_tail") or failure.get("stdout_tail")
                detail = f"; command={argv!r}; output={str(output).strip()!r}"
            raise SafetyGateError(
                f"Safety scenario failed: {item.get('id')}{detail}"
            )
        commands = item.get("commands")
        if not isinstance(commands, list):
            raise SafetyGateError("Safety scenario commands must be a list")
        for command in commands:
            if not isinstance(command, Mapping):
                raise SafetyGateError("Safety command evidence must be an object")
            argv = command.get("argv")
            exit_code = command.get("exit_code")
            if (
                not isinstance(argv, list)
                or not argv
                or any(not isinstance(value, str) for value in argv)
                or type(exit_code) is not int
            ):
                raise SafetyGateError("Safety command evidence is malformed")
            executable = Path(argv[0]).name
            if executable not in ALLOWED_EXECUTABLES:
                raise SafetyGateError(
                    f"Safety scenario attempted an unapproved executable: {executable}"
                )
    return {
        "schema_version": 1,
        "platform": "arch-linux-disposable-container",
        "passed": True,
        "runtime_tools_executed": False,
        "host_root_targeted": False,
        "scenarios": values,
    }


def _command_evidence(
    argv: Sequence[str],
    *,
    env: Mapping[str, str],
) -> dict[str, object]:
    result = subprocess.run(
        list(argv),
        cwd=ROOT,
        env=dict(env),
        text=True,
        capture_output=True,
        check=False,
        timeout=600,
    )
    return {
        "argv": list(argv),
        "exit_code": result.returncode,
        "stdout_tail": result.stdout[-2000:],
        "stderr_tail": result.stderr[-2000:],
    }


def _scenario(
    scenario_id: str,
    commands: Sequence[Sequence[str]],
    *,
    env: Mapping[str, str],
    detail: str,
) -> dict[str, object]:
    evidence = [_command_evidence(command, env=env) for command in commands]
    return {
        "id": scenario_id,
        "passed": all(item["exit_code"] == 0 for item in evidence),
        "commands": evidence,
        "detail": detail,
    }


def _collision_scenario() -> dict[str, object]:
    sys.path.insert(0, str(ROOT / "src"))
    from blackforge.backend import BackendError, PacmanBackend
    from blackforge.catalog import Catalog
    from blackforge.models import Tool
    from blackforge.sources import InstallReferenceResolver, bundled_arch_catalog

    blackarch = Catalog(
        tools=[Tool("nmap", "fixture", "collision fixture", "blackarch-scanner")],
        source="https://www.blackarch.org/tools.html",
        fetched_at="2026-08-11T00:00:00+00:00",
    )
    references = InstallReferenceResolver(
        blackarch=blackarch,
        arch=bundled_arch_catalog(),
    ).resolve_many(("blackarch:nmap", "arch:extra/nmap"))
    install_targets = tuple(reference.package_target for reference in references)
    if install_targets != ("extra/nmap", "blackarch/nmap"):
        raise SafetyGateError("Source collision did not preserve distinct install targets")
    try:
        PacmanBackend(dry_run=True).operation_targets("remove", references)
    except BackendError:
        pass
    else:
        raise SafetyGateError("Source collision produced an ambiguous removal target")
    return {
        "id": "collision",
        "passed": True,
        "commands": [],
        "detail": "Distinct source-qualified installs; ambiguous local removal rejected",
    }


def _download_failure_scenario() -> dict[str, object]:
    sys.path.insert(0, str(ROOT / "src"))
    from blackforge.transactions import classify_retry

    first = classify_retry("connection timed out", attempt=1, max_attempts=2)
    final = classify_retry("connection timed out", attempt=2, max_attempts=2)
    if not first.retryable or final.retryable:
        raise SafetyGateError("Download retry classification is not bounded")
    return {
        "id": "download-failure",
        "passed": True,
        "commands": [],
        "detail": "Recognized pre-apply network failures retry once, then stop",
    }


def _native_environment(
    work_root: Path,
    base: Mapping[str, str] | None = None,
) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    checkout_source = str(ROOT / "src")
    current_pythonpath = env.get("PYTHONPATH")
    env["PYTHONPATH"] = os.pathsep.join(
        value for value in (checkout_source, current_pythonpath) if value
    )
    env.update(
        {
            "XDG_STATE_HOME": str(work_root / "state"),
            "XDG_CACHE_HOME": str(work_root / "cache"),
            "XDG_DATA_HOME": str(work_root / "data"),
        }
    )
    return env


def run_native_scenarios(work_root: Path) -> dict[str, object]:
    if not Path("/etc/arch-release").is_file() or shutil.which("pacman") is None:
        raise SafetyGateError("Native transaction safety requires Arch Linux and pacman")
    if os.environ.get("BLACKFORGE_DISPOSABLE_ARCH") != "1":
        raise SafetyGateError(
            "Refusing package mutations outside an acknowledged disposable Arch container"
        )
    blackforge = shutil.which("blackforge")
    python = shutil.which("python")
    if blackforge is None or python is None:
        raise SafetyGateError("Installed blackforge and python commands are required")
    work_root.mkdir(parents=True, exist_ok=True)
    env = _native_environment(work_root)
    scenarios: list[dict[str, object]] = [
        _collision_scenario(),
        _scenario(
            "dependency",
            ((blackforge, "--dry-run", "install", "arch:extra/nmap"),),
            env=env,
            detail="Read-only pacman preview records the resolved dependency closure",
        ),
        _download_failure_scenario(),
        _scenario(
            "drift",
            (
                (
                    python,
                    "-m",
                    "pytest",
                    "-q",
                    "tests/test_v06_plan_v2.py::test_compare_plans_reports_package_and_database_drift",
                ),
            ),
            env=env,
            detail="Package and sync-database drift invalidate the confirmed digest",
        ),
        _scenario(
            "install-remove",
            (
                (blackforge, "--yes", "install", "arch:extra/nmap"),
                (blackforge, "--yes", "remove", "arch:extra/nmap"),
            ),
            env=env,
            detail="Signed official package install/remove smoke; nmap is never executed",
        ),
        _scenario(
            "interrupted-apply",
            (
                (
                    python,
                    "-m",
                    "pytest",
                    "-q",
                    "tests/test_v06_transactions.py::test_incomplete_phase_reconciles_without_blind_resume",
                ),
            ),
            env=env,
            detail="Interrupted applying phase reconciles to explicit recovery guidance",
        ),
        _scenario(
            "replacement",
            ((python, "-m", "pytest", "-q", "tests/test_v06_plan_v2.py"),),
            env=env,
            detail="Resolved plans bind conflict, replacement, and removal evidence",
        ),
        _scenario(
            "lock-contention",
            ((python, "-m", "pytest", "-q", "tests/test_v06_operations.py"),),
            env=env,
            detail="The stable system-wide lock serializes package-state mutations",
        ),
        _scenario(
            "repository-refresh",
            (
                (blackforge, "--yes", "update", "repositories"),
                (blackforge, "--dry-run", "update", "packages"),
            ),
            env=env,
            detail="Repository refresh is separately recorded before a fresh preview",
        ),
        _scenario(
            "upgrade-recording",
            ((blackforge, "--yes", "update", "packages"),),
            env=env,
            detail="A full upgrade uses empty-target pacman -Su and a durable journal",
        ),
    ]
    report = build_safety_report(scenarios)
    report["work_root"] = str(work_root)
    return report


def _arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--work-root", type=Path)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _arguments(argv)
    if args.work_root is not None:
        report = run_native_scenarios(args.work_root.absolute())
    else:
        with tempfile.TemporaryDirectory(prefix="blackforge-safety-") as value:
            report = run_native_scenarios(Path(value))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"Wrote {len(REQUIRED_SCENARIOS)} passing scenarios to {args.output}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SafetyGateError as exc:
        print(f"transaction safety: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

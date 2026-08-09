#!/usr/bin/env python3
"""Check bounded Arch package metadata and downloads without installing them."""

from __future__ import annotations

import argparse
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from blackforge.backend import (
    BackendError,
    CommandResult,
    Runner,
    validate_package_targets,
)
from blackforge.community import resolve_community_preset
from blackforge.storage import atomic_write_json

MAX_PACKAGES = 64
_NETWORK_MARKERS = (
    "could not resolve host",
    "failed retrieving file",
    "failed to synchronize",
    "connection timed out",
    "connection reset",
    "network is unreachable",
)
_MISSING_MARKERS = (
    "was not found",
    "target not found",
    "database not found",
)


@dataclass(frozen=True, slots=True)
class DownloadCheck:
    name: str
    status: str
    repository: str | None = None
    version: str | None = None
    note: str = ""
    error_kind: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "status": self.status,
            "repository": self.repository,
            "version": self.version,
            "note": self.note,
            "error_kind": self.error_kind,
        }


def _detail(result: CommandResult) -> str:
    return (result.stderr or result.stdout).strip()


def _error_kind(detail: str) -> str:
    lowered = detail.casefold()
    if any(marker in lowered for marker in _NETWORK_MARKERS):
        return "network"
    if any(marker in lowered for marker in _MISSING_MARKERS):
        return "package"
    return "pacman"


def _info_fields(output: str) -> tuple[str | None, str | None]:
    fields: dict[str, str] = {}
    for line in output.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        fields[key.strip().casefold()] = value.strip()
    return fields.get("repository"), fields.get("version")


def classify_result(
    name: str,
    info_result: CommandResult,
    download_result: CommandResult | None,
) -> DownloadCheck:
    if info_result.returncode != 0:
        detail = _detail(info_result)
        kind = _error_kind(detail)
        return DownloadCheck(
            name,
            "unavailable" if kind == "package" else "error",
            note=detail or "pacman metadata query failed",
            error_kind=kind,
        )
    repository, version = _info_fields(info_result.stdout)
    if download_result is None:
        return DownloadCheck(
            name,
            "resolvable",
            repository,
            version,
            "pacman metadata resolved; archive download was not requested",
        )
    if download_result.returncode == 0:
        return DownloadCheck(
            name,
            "downloadable",
            repository,
            version,
            "signed package archive downloaded; package was not installed or executed",
        )
    detail = _detail(download_result)
    kind = _error_kind(detail)
    return DownloadCheck(
        name,
        "unavailable" if kind == "package" else "error",
        repository,
        version,
        detail or "pacman archive download failed",
        kind,
    )


def _validated_packages(packages: Iterable[str]) -> tuple[str, ...]:
    values = tuple(sorted(set(packages)))
    if not values:
        raise ValueError("At least one package is required")
    if len(values) > MAX_PACKAGES:
        raise ValueError(f"At most {MAX_PACKAGES} packages may be checked at once")
    try:
        values = tuple(validate_package_targets(values))
    except BackendError as exc:
        raise ValueError(str(exc)) from exc
    return values


def packages_from_preset(preset_id: str) -> tuple[str, ...]:
    preset = resolve_community_preset(preset_id)
    targets = (
        reference.removeprefix("arch:")
        if reference.startswith("arch:")
        else f"blackarch/{reference.removeprefix('blackarch:')}"
        for reference in preset.packages
    )
    return _validated_packages(targets)


def check_packages(
    packages: Iterable[str],
    runner: Runner,
    cache: Path,
    *,
    checked_at: str | None = None,
) -> dict[str, object]:
    values = _validated_packages(packages)
    cache.mkdir(parents=True, exist_ok=True)
    checks: list[DownloadCheck] = []
    for name in values:
        info = runner.run(["pacman", "-Si", "--", name], capture=True)
        download = None
        if info.returncode == 0:
            download = runner.run(
                [
                    "pacman",
                    "-Sw",
                    "--noconfirm",
                    "--downloadonly",
                    "--cachedir",
                    str(cache),
                    "--",
                    name,
                ],
                capture=True,
            )
        checks.append(classify_result(name, info, download))
    timestamp = checked_at or datetime.now(timezone.utc).isoformat()
    return {
        "schema_version": 1,
        "checked_at": timestamp,
        "scope": "package-metadata-and-archive-download-only",
        "runtime_tested": False,
        "checks": [check.to_dict() for check in checks],
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", action="append", default=[])
    parser.add_argument("--preset", action="append", default=[])
    parser.add_argument("--output", type=Path)
    parser.add_argument("--cache", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    packages = list(args.package)
    for preset_id in args.preset:
        packages.extend(packages_from_preset(preset_id))
    if args.cache:
        report = check_packages(packages, Runner(), args.cache)
    else:
        with tempfile.TemporaryDirectory(prefix="blackforge-downloads-") as raw_cache:
            report = check_packages(packages, Runner(), Path(raw_cache))
    if args.output:
        atomic_write_json(args.output, report)
    else:
        import json

        print(json.dumps(report, indent=2, ensure_ascii=False))
    statuses = {str(item["status"]) for item in report["checks"]}
    return 0 if statuses <= {"downloadable", "resolvable"} else 1


if __name__ == "__main__":
    raise SystemExit(main())

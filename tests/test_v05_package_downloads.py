from __future__ import annotations

from pathlib import Path

import pytest

from blackforge.backend import CommandResult
from scripts.check_package_downloads import (
    check_packages,
    classify_result,
    packages_from_preset,
)


class RecordingRunner:
    def __init__(self, *, success: bool = True) -> None:
        self.success = success
        self.calls: list[list[str]] = []

    def run(self, args, **_kwargs) -> CommandResult:
        call = list(args)
        self.calls.append(call)
        if "-Si" in call:
            return CommandResult(
                call,
                0,
                stdout="Repository      : extra\nName            : nmap\nVersion         : 7.97-1\n",
            )
        return CommandResult(call, 0 if self.success else 1)


def _result(returncode: int, *, stderr: str = "") -> CommandResult:
    return CommandResult([], returncode, stderr=stderr)


def test_download_checker_uses_list_form_and_never_installs(tmp_path: Path) -> None:
    runner = RecordingRunner()
    report = check_packages(["nmap"], runner, tmp_path)
    assert report["checks"][0]["status"] == "downloadable"
    assert all("-S" not in call for call in runner.calls)
    download = next(call for call in runner.calls if "-Sw" in call)
    assert "--downloadonly" in download
    assert download[-2:] == ["--", "nmap"]


def test_download_checker_separates_missing_from_network_failure() -> None:
    missing = classify_result(
        "gone",
        _result(1, stderr="error: package 'gone' was not found"),
        None,
    )
    network = classify_result(
        "nmap",
        _result(0),
        _result(1, stderr="Could not resolve host: mirror.example"),
    )
    assert missing.status == "unavailable"
    assert network.status == "error"
    assert network.error_kind == "network"


def test_download_checker_rejects_unbounded_or_unsafe_input(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="64"):
        check_packages([f"tool-{index}" for index in range(65)], RecordingRunner(), tmp_path)
    with pytest.raises(ValueError, match="invalid|Unsafe"):
        check_packages(["--overwrite"], RecordingRunner(), tmp_path)


def test_reviewed_preset_preserves_repository_qualified_pacman_targets() -> None:
    assert packages_from_preset("network-observation") == (
        "blackarch/amass",
        "extra/nmap",
        "extra/tcpdump",
        "extra/wireshark-cli",
    )


def test_download_checker_preserves_repository_qualification(tmp_path: Path) -> None:
    runner = RecordingRunner()
    check_packages(["blackarch/amass", "extra/nmap"], runner, tmp_path)
    queried = [call[-1] for call in runner.calls if "-Si" in call]
    assert queried == ["blackarch/amass", "extra/nmap"]

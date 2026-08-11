from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from blackforge import cli
from blackforge.backend import CommandResult
from blackforge.install_center import probe_readiness

ROOT = Path(__file__).resolve().parents[1]


class _FreshArchBackend:
    enabled = False
    mutations: ClassVar[list[str]] = []
    script_path: Path

    def __init__(self, **_kwargs: object) -> None:
        self.keyring_root = self.script_path.parent / "gnupg"
        self.keyring_root.mkdir(exist_ok=True)

    @property
    def supported(self) -> bool:
        return True

    @property
    def repo_enabled(self) -> bool:
        return type(self).enabled

    def require_supported(self) -> None:
        return None

    def download_strap(self, **_kwargs: object):
        self.script_path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        return self.script_path, "a" * 64, "00688950aaf5e5804d2abebb8d3d3ea1d28525ed", True

    def enable_repo(self, _script: Path) -> CommandResult:
        type(self).enabled = True
        type(self).mutations.append("enable-blackarch")
        return CommandResult(("strap.sh",), 0, "", "")

    def configure_reference_resolver(self, _resolver: object) -> None:
        return None

    def plan_metadata(self, _operation: str, _requested: tuple[str, ...]):
        return None


def test_readiness_probe_has_six_fields_and_one_separate_setup_action(tmp_path: Path):
    _FreshArchBackend.script_path = tmp_path / "strap.sh"
    _FreshArchBackend.enabled = False
    backend = _FreshArchBackend()

    report = probe_readiness(backend, home=tmp_path, system_name="Linux")

    assert tuple(item.key for item in report.items) == (
        "platform",
        "pacman",
        "blackarch_repository",
        "keyring",
        "user_state",
        "completions",
    )
    assert tuple(action.key for action in report.actions) == ("enable-blackarch",)
    assert report.actions[0].requires_confirmation is True


def test_fresh_arch_user_reaches_install_preview_in_two_commands(
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    _FreshArchBackend.script_path = tmp_path / "strap.sh"
    _FreshArchBackend.enabled = False
    _FreshArchBackend.mutations = []
    monkeypatch.setattr(cli, "PacmanBackend", _FreshArchBackend)

    assert cli.run(["--yes", "setup"]) == 0
    assert cli.run(["--dry-run", "install", "blackarch:amass"]) == 0

    output = capsys.readouterr().out
    assert "Operation: install" in output
    assert _FreshArchBackend.mutations == ["enable-blackarch"]


def test_ci_requires_a_native_arch_first_run_job() -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )
    section = workflow.split("  arch-first-run:", maxsplit=1)[1]
    assert "container: archlinux:base-devel" in section
    assert "systemd-tmpfiles --create" in section
    assert "blackforge.tmpfiles" in section
    assert "--dry-run setup" in section
    assert "--dry-run install blackarch:amass" in section
    assert "PYTHONPATH=src python -m pytest" in section

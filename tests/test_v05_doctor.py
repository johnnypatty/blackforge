from __future__ import annotations

import json
from pathlib import Path

import pytest

from blackforge import cli
from blackforge import doctor as doctor_commands
from blackforge.doctor import RepairAction, apply_doctor_repairs, doctor_repair_plan


def _xdg(tmp_path: Path) -> dict[str, str]:
    return {
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "XDG_STATE_HOME": str(tmp_path / "state"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
    }


def test_doctor_repairs_only_xdg_roots(tmp_path: Path) -> None:
    actions = doctor_repair_plan(_xdg(tmp_path), install_completions=True)
    assert actions
    assert all(tmp_path in action.path.parents for action in actions)
    assert {action.kind for action in actions} >= {
        "create-directory",
        "install-completion",
    }


def test_doctor_dry_run_writes_nothing(tmp_path: Path) -> None:
    action = RepairAction(
        "create-directory",
        tmp_path / "state" / "blackforge",
        "missing user state directory",
        tmp_path / "state",
    )
    result = apply_doctor_repairs([action], dry_run=True)
    assert result[0].status == "planned"
    assert not action.path.exists()


def test_doctor_removes_only_invalid_regular_json_cache(tmp_path: Path) -> None:
    env = _xdg(tmp_path)
    cache = tmp_path / "cache" / "blackforge"
    cache.mkdir(parents=True)
    invalid = cache / "broken.json"
    valid = cache / "valid.json"
    invalid.write_text("{broken", encoding="utf-8")
    valid.write_text('{"ok": true}\n', encoding="utf-8")
    actions = doctor_repair_plan(env)
    removals = [action for action in actions if action.kind == "remove-invalid-cache"]
    assert [action.path for action in removals] == [invalid]
    results = apply_doctor_repairs(removals)
    assert results[0].status == "fixed"
    assert not invalid.exists()
    assert valid.exists()


def test_doctor_rejects_action_outside_approved_root(tmp_path: Path) -> None:
    action = RepairAction(
        "create-directory",
        tmp_path / "outside",
        "unsafe",
        tmp_path / "approved",
    )
    result = apply_doctor_repairs([action])
    assert result[0].status == "failed"
    assert not action.path.exists()


def test_cli_doctor_dry_run_takes_precedence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
) -> None:
    action = RepairAction(
        "create-directory",
        tmp_path / "state" / "blackforge",
        "missing",
        tmp_path / "state",
    )
    monkeypatch.setattr(doctor_commands, "doctor_repair_plan", lambda **_kwargs: [action])
    monkeypatch.setattr(cli.PacmanBackend, "supported", property(lambda _self: False))
    result = cli.run(["--json", "--dry-run", "doctor", "--fix"])
    assert result == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["repairs"][0]["status"] == "planned"
    assert not action.path.exists()


def test_cli_doctor_failed_repair_returns_operational_error_and_continues(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
) -> None:
    failed = RepairAction(
        "create-directory",
        tmp_path / "outside",
        "unsafe",
        tmp_path / "approved",
    )
    safe = RepairAction(
        "create-directory",
        tmp_path / "state" / "blackforge",
        "missing",
        tmp_path / "state",
    )
    monkeypatch.setattr(doctor_commands, "doctor_repair_plan", lambda **_kwargs: [failed, safe])
    monkeypatch.setattr(cli.PacmanBackend, "supported", property(lambda _self: True))
    monkeypatch.setattr(cli.PacmanBackend, "repo_enabled", property(lambda _self: True))
    assert cli.run(["--json", "doctor", "--fix"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert [item["status"] for item in payload["repairs"]] == ["failed", "fixed"]
    assert safe.path.is_dir()

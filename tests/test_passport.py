import argparse
import json
import subprocess

import pytest

from blackforge import passport, platform_support
from blackforge.commands import portable
from blackforge.workspaces import create_workspace


def test_inventory_roundtrip_omits_local_paths_and_preserves_ambiguity(
    tmp_path, monkeypatch
):
    folder = tmp_path / "private workspace"
    create_workspace(folder, ["arch:core/audit", "arch:extra/clamav", "blackarch:aide"])
    data = passport.export_workspace(folder)
    assert set(data) == {"format", "packages"}
    assert str(tmp_path) not in json.dumps(data)
    path = tmp_path / "inventory.json"
    passport.save_new(path, data)
    with pytest.raises(FileExistsError):
        passport.save_new(path, data)
    assert passport.read_inventory(path) == passport.read_inventory(folder)
    monkeypatch.setattr(passport, "host_id", lambda: "arch")
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: pytest.fail("offline comparison")
    )
    report = passport.compare(data["packages"], "ubuntu")
    assert [row["status"] for row in report["entries"]] == [
        "equivalent",
        "direct",
        "review",
    ]
    assert report["entries"][0]["package"] == "auditd"
    assert report["mapped"] == 2 and report["total"] == 3
    assert all(row["availability"] == "unknown" for row in report["entries"])


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"format": "forgepassport/1", "packages": ["../outside"]},
        {
            "format": "forgepassport/1",
            "packages": ["arch:core/audit"],
            "run": "anything",
        },
        {"format": "forgepassport/1", "packages": ["arch:core/audit"] * 2},
        {"format": "forgepassport/1", "packages": [42]},
        {"format": "forgepassport/1", "packages": []},
    ],
)
def test_bad_passports_are_rejected(tmp_path, data):
    path = tmp_path / "untrusted.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        passport.read_inventory(path)


def test_native_apt_observation_is_separate_from_mapping(monkeypatch):
    monkeypatch.setattr(passport, "host_id", lambda: "debian")

    def fake_run(cmd, **kwargs):
        assert cmd[-2:] == ["policy", "clamav"]
        assert kwargs["timeout"] <= 10
        return subprocess.CompletedProcess(cmd, 0, "clamav:\n  Candidate: 1.2\n", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    row = passport.compare(["arch:extra/clamav"], None)["entries"][0]
    assert row["availability"] == "local-candidate"
    assert row["version"] == "1.2"
    assert passport.compare(["arch:extra/clamav"], "fedora")["mapped"] == 0


@pytest.mark.parametrize("outcome", ["timeout", "error", "none"])
def test_offline_apt_failures_do_not_claim_availability(monkeypatch, outcome):
    monkeypatch.setattr(passport, "host_id", lambda: "ubuntu")

    def run(cmd, **kwargs):
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(cmd, 6)
        return subprocess.CompletedProcess(cmd, int(outcome == "error"), "Candidate: (none)", "")

    monkeypatch.setattr(subprocess, "run", run)
    item = passport.compare(["arch:extra/clamav"], None)["entries"][0]
    assert item["availability"] == ("no-local-candidate" if outcome == "none" else "unknown")
    assert item["version"] is None


def test_unknown_linux_with_pacman_is_not_arch(monkeypatch):
    monkeypatch.setattr(platform_support.platform, "system", lambda: "Linux")
    monkeypatch.setattr(
        platform_support.platform, "freedesktop_os_release", lambda: {"ID": "debian"}
    )
    monkeypatch.setattr(
        platform_support.shutil, "which", lambda binary: "/usr/bin/" + binary
    )
    assert platform_support.system_info()["mode"] == "catalog-only"
    assert not platform_support.native_supported()


def test_explicit_read_only_rejects_writes_before_dispatch():
    for command in ["install", "interactive", "remove", "future-command", "tui"]:
        with pytest.raises(ValueError, match="Read-only"):
            portable.check_mode(argparse.Namespace(command=command, read_only=True))
    with pytest.raises(ValueError):
        portable.check_mode(
            argparse.Namespace(command="passport", output="file", read_only=True)
        )
    portable.check_mode(argparse.Namespace(command="search", read_only=True))


def test_cli_round_trip_and_read_only_file_guard(tmp_path, capsys):
    from blackforge.cli import run

    root = tmp_path / "demo"
    create_workspace(root, ["arch:extra/clamav"])
    target = tmp_path / "inventory.json"
    argv = ["passport", "export", str(root), "--output", str(target), "--json"]
    assert run([*argv, "--read-only"]) == 2
    assert not target.exists()
    assert run([*argv, "--dry-run"]) == 0
    assert not target.exists()
    assert run(argv) == 0
    capsys.readouterr()
    assert run(["passport", "check", str(target), "--distro", "ubuntu", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["mapped"] == 1

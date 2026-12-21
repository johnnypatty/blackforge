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
    cross = passport.compare(["arch:extra/clamav"], "fedora")["entries"][0]
    assert cross["package"] == "clamav" and cross["availability"] == "unknown"


@pytest.mark.parametrize(
    "target, prefix, cli, unverified",
    [
        ("debian", "https://packages.debian.org/trixie/", "tshark", "trivy"),
        ("ubuntu", "https://packages.ubuntu.com/noble/", "tshark", "gitleaks"),
        ("fedora", "https://packages.fedoraproject.org/pkgs/", "wireshark-cli", "apparmor"),
    ],
)
def test_reviewed_targets(target, prefix, cli, unverified, monkeypatch, capsys):
    from blackforge.cli import run

    monkeypatch.setattr(passport, "host_id", lambda: "unknown")
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("not offline"))
    assert run(["compatibility", "--distro", target, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["mapped"] >= 6
    rows = {r["reference"]: r for r in result["entries"]}
    assert rows["arch:core/audit"]["package"] == ("audit" if target == "fedora" else "auditd")
    assert rows["arch:extra/wireshark-qt"]["package"] == "wireshark"
    assert rows["arch:extra/wireshark-cli"]["package"] == cli
    assert "GUI" in rows["arch:extra/wireshark-qt"]["split_note"]
    assert "CLI" in rows["arch:extra/wireshark-cli"]["split_note"]
    for row in rows.values():
        if row["package"]:
            assert row["official_url"].startswith(prefix)
            assert row["official_url"].rstrip("/").endswith("/" + row["package"])
            assert row["review_date"] == "2026-12-21"
    unknown = ["blackarch:clamav", "arch:extra/cargo-audit", f"arch:extra/{unverified}"]
    assert passport.compare(unknown, target)["review"] == 3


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


def test_diff_order_and_direction(tmp_path, capsys, monkeypatch):
    from blackforge.cli import run

    before = tmp_path / "workspace"
    after = tmp_path / "after.json"
    common = ["arch:extra/clamav", "blackarch:aide"]
    create_workspace(before, common)
    packages = [*reversed(common), "arch:core/audit"]
    passport.save_new(after, {"format": "forgepassport/1", "packages": packages})
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("not offline"))

    def snapshot():
        return {
            p: (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
            for p in tmp_path.rglob("*")
        }

    initial = snapshot()
    argv = ["--read-only", "passport", "diff", str(before), str(after)]
    assert run([*argv, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["added"] == ["arch:core/audit"]
    assert result["removed"] == []
    assert result["unchanged"] == common
    assert result["counts"] == {"added": 1, "removed": 0, "unchanged": 2}
    reverse = passport.diff(after, before)
    assert reverse["removed"] == ["arch:core/audit"]
    assert reverse["counts"] == {"added": 0, "removed": 1, "unchanged": 2}
    assert passport.diff(before, before)["unchanged"] == common
    assert run(argv) == 0
    output = capsys.readouterr().out
    assert "arch:core/audit" in output and "unchanged" in output.lower() and "2" in output
    assert all(item not in output for item in common)
    assert snapshot() == initial
    reordered = tmp_path / "reordered.json"
    passport.save_new(reordered, {"format": "forgepassport/1", "packages": packages[::-1]})
    assert passport.diff(before, reordered) == result


def test_diff_invalid_second(tmp_path, capsys):
    from blackforge.cli import run

    before = tmp_path / "private-before"
    create_workspace(before, ["arch:core/audit"])
    after = tmp_path / "private-after"
    after.mkdir()
    argv = ["passport", "diff", str(before), str(after)]
    assert run([*argv, "--json"]) == 2
    captured = capsys.readouterr()
    assert set(json.loads(captured.out)) == {"error"}
    assert not captured.err
    assert run(argv) == 2
    plain = capsys.readouterr()
    assert not plain.out and plain.err
    for forbidden in (before.name, after.name, tmp_path.name, "arch:core/audit"):
        assert forbidden not in captured.out + plain.err

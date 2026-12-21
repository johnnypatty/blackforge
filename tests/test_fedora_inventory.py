import json
import subprocess

import pytest

from blackforge import passport, platform_support


@pytest.mark.parametrize("distro", ["ubuntu", "debian"])
def test_original_apt_mappings(monkeypatch, distro):
    monkeypatch.setattr(passport, "host_id", lambda: "fedora")
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: pytest.fail("foreign query")
    )
    expected = {
        "arch:extra/apparmor": "apparmor",
        "arch:extra/clamav": "clamav",
        "arch:extra/lynis": "lynis",
        "arch:core/audit": "auditd",
    }
    entries = passport.compare(list(expected), distro)["entries"]
    assert {e["reference"]: e["package"] for e in entries} == expected


def test_foreign_fedora(monkeypatch):
    monkeypatch.setattr(passport, "host_id", lambda: "debian")
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: pytest.fail("foreign query")
    )
    assert (
        passport.compare(["arch:core/audit"], "fedora")["basis"]
        == "offline name mapping"
    )


def test_catalog_only(monkeypatch):
    monkeypatch.setattr(platform_support, "host_id", lambda: "fedora")
    monkeypatch.setattr(platform_support.shutil, "which", lambda name: name)
    info = platform_support.system_info()
    assert info["mode"] == "catalog-only"
    assert info["dnf_inventory"]


def standard_repos():
    return [
        {
            "id": name,
            "is_enabled": True,
            "pkg_gpgcheck": True,
            "skip_if_unavailable": False,
            "base_url": [],
            "mirrorlist": "",
            "metalink": f"https://mirrors.fedoraproject.org/metalink?repo={repo}&arch=x86_64",
        }
        for name, repo in [("fedora", "fedora-44"), ("updates", "updates-released-f44")]
    ]


@pytest.mark.parametrize("all_conflict", [True, False])
def test_conflicts_are_per_package(monkeypatch, all_conflict):
    monkeypatch.setattr(passport, "host_id", lambda: "fedora")
    rows = [
        "audit|4.1-1.fc44|fedora",
        "audit|4.1-2.fc44|fedora",
        "clamav|1.4-1.fc44|fedora",
        "clamav|1.4-1.fc44|updates",
    ]
    if all_conflict:
        rows.append("clamav|1.4-2.fc44|updates")

    def run(args, **kw):
        if "repoquery" in args:
            assert args[-2:] == ["audit", "clamav"]
            return subprocess.CompletedProcess(args, 0, "\n".join(rows), "")
        return subprocess.CompletedProcess(args, 0, json.dumps(standard_repos()), "")

    monkeypatch.setattr(subprocess, "run", run)
    entries = passport.compare(["arch:core/audit", "arch:extra/clamav"], None)[
        "entries"
    ]
    assert {e["package"]: (e["availability"], e["version"]) for e in entries} == {
        "audit": ("unknown", None),
        "clamav": ("unknown", None)
        if all_conflict
        else ("local-candidate", "1.4-1.fc44"),
    }


@pytest.mark.parametrize(
    "case",
    [
        "trusted",
        "updates",
        "third-party",
        "wrong-host",
        "wrong-repo",
        "alternate",
        "partial-cache",
        "timeout",
        "absent",
        "stderr",
        "malformed",
        "bare-colon",
        "double-epoch",
        "no-release",
        "bad-epoch",
        "extra-release",
        "bad-json",
        "empty",
        "conflict",
        "error",
    ],
)
def test_cache_only(monkeypatch, case):
    monkeypatch.setattr(passport, "host_id", lambda: "fedora")
    repos = standard_repos()
    if case == "partial-cache":
        repos[0]["skip_if_unavailable"] = True
    if case == "wrong-host":
        repos[0]["metalink"] = "https://example.org/metalink?repo=fedora-44&arch=x86_64"
    if case == "wrong-repo":
        repos[0]["metalink"] = repos[1]["metalink"]
    if case == "alternate":
        repos[0]["base_url"] = ["https://example.org/"]

    def run(args, **kw):
        assert args[0] == "/usr/bin/dnf5"
        assert {"--cacheonly", "--no-plugins", "--repo=fedora,updates"} <= set(args)
        assert 0 < kw["timeout"] <= 30
        if case == "absent":
            raise FileNotFoundError
        if case == "timeout":
            raise subprocess.TimeoutExpired(args, 1)
        if "repoquery" in args:
            assert args[-1] == "audit" and "unreviewed" not in args
            output = {
                "third-party": "audit|4.1-1.fc44|custom",
                "updates": "audit|1:4.1-1.fc44|updates",
                "conflict": "audit|4.1-1.fc44|fedora\naudit|4.1-2.fc44|updates",
                "empty": "",
                "malformed": "audit|4.1-1.fc44|fedora\n?",
                "bare-colon": "audit|:|fedora",
                "double-epoch": "audit|1:2:3|updates",
                "no-release": "audit|4.1|fedora",
                "bad-epoch": "audit|abc:4.1-1.fc44|fedora",
                "extra-release": "audit|4.1-1-2|fedora",
            }.get(case, "audit|4.1-1.fc44|fedora")
        else:
            output = "{" if case == "bad-json" else json.dumps(repos)
        return subprocess.CompletedProcess(
            args, int(case == "error"), output, "warning" if case == "stderr" else ""
        )

    monkeypatch.setattr(subprocess, "run", run)
    entry, other = passport.compare(["arch:core/audit", "arch:extra/unreviewed"], None)[
        "entries"
    ]
    assert other["availability"] == "unknown"
    if case in {"trusted", "updates"}:
        assert (entry["availability"], entry["version"]) == (
            "local-candidate",
            "1:4.1-1.fc44" if case == "updates" else "4.1-1.fc44",
        )
    else:
        assert (entry["availability"], entry["version"]) == ("unknown", None)

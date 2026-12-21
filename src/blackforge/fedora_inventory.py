"""Read standard Fedora repositories from the local DNF5 cache only."""

import json
import os
import re
import subprocess

from .package_mappings import reviewed

DNF = "/usr/bin/dnf5"
_ORIGINS = {"fedora": "fedora-", "updates": "updates-released-f"}
# Full package EVR: optional numeric epoch, then version and release.
_COMPONENT = r"[A-Za-z0-9][A-Za-z0-9_+~.^]*"
_EVR = re.compile(rf"(?:[0-9]+:)?{_COMPONENT}-{_COMPONENT}")


def _query(*args: str) -> str:
    result = subprocess.run(
        [
            DNF,
            "--quiet",
            "--cacheonly",
            "--no-plugins",
            "--repo=fedora,updates",
            *args,
        ],
        capture_output=True,
        env={**os.environ, "LC_ALL": "C", "PATH": "/usr/bin:/bin"},
        encoding="utf-8",
        timeout=15,
        check=False,
    )
    return "" if result.returncode or result.stderr else result.stdout


def _standard_repos(data: object) -> bool:
    if not isinstance(data, list) or len(data) != len(_ORIGINS):
        return False
    origins = {}
    for row in data:
        if not isinstance(row, dict):
            return False
        name = row.get("id")
        link = row.get("metalink")
        if (
            not isinstance(name, str)
            or name not in _ORIGINS
            or not isinstance(link, str)
            or row.get("is_enabled") is not True
            or row.get("pkg_gpgcheck") is not True
            or row.get("skip_if_unavailable") is not False
            or row.get("base_url") != []
            or row.get("mirrorlist") != ""
        ):
            return False
        match = re.fullmatch(
            r"https://mirrors\.fedoraproject\.org/metalink\?repo="
            + _ORIGINS[name]
            + r"([0-9]+&arch=[a-zA-Z0-9_]+)",
            link,
        )
        if not match:
            return False
        origins[name] = match[1]
    return origins.keys() == _ORIGINS.keys() and len(set(origins.values())) == 1


def observe(packages: tuple[str, ...]) -> dict[str, str]:
    allowed = {m.package for m in reviewed("fedora").values()}
    names = sorted(allowed.intersection(packages))
    if not names:
        return {}
    try:
        if not _standard_repos(json.loads(_query("repo", "info", "--json"))):
            return {}
        output = _query(
            "repoquery",
            "--available",
            "--queryformat=%{name}|%{evr}|%{repoid}\\n",
            *names,
        )
    except (OSError, subprocess.TimeoutExpired, ValueError, RecursionError):
        return {}
    versions: dict[str, set[str]] = {}
    for row in output.splitlines():
        fields = row.split("|")
        if len(fields) != 3:
            return {}
        name, version, repo = fields
        if (
            name not in names
            or repo not in _ORIGINS
            or len(version) > 256
            or not _EVR.fullmatch(version)
        ):
            return {}
        versions.setdefault(name, set()).add(version)
    return {
        name: v for name, values in versions.items() if len(values) == 1 for v in values
    }

"""Data-only ForgePassport inventory and distro comparisons."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from . import fedora_inventory
from .package_mappings import reviewed
from .platform_support import ARCH_IDS, host_id
from .sources import SourceError, parse_source_qualified_reference
from .workspaces import MAX_WORKSPACE_PACKAGES, read_workspace

FORMAT = "forgepassport/1"
LIMIT = 128 * 1024


def _validate(items: object) -> list[str]:
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_WORKSPACE_PACKAGES:
        raise ValueError(f"Expected 1 to {MAX_WORKSPACE_PACKAGES} workspace references")
    for item in items:
        if not isinstance(item, str) or len(item) > 256:
            raise ValueError("Invalid reference")
        try:
            parsed = parse_source_qualified_reference(item)
        except SourceError:
            raise ValueError(
                "Expected arch:repository/name or blackarch:name"
            ) from None
        if parsed.identity != item:
            raise ValueError("Noncanonical package identity")
    if len(set(items)) != len(items):
        raise ValueError("Duplicate package identity")
    return sorted(items)


def export_workspace(workspace: Path) -> dict:
    if workspace.is_symlink():
        raise ValueError("Use the original workspace directory")
    return {
        "format": FORMAT,
        "packages": _validate(list(read_workspace(workspace).packages)),
    }


def save_new(path: Path, data: dict) -> None:
    encoded = (json.dumps(data, indent=2) + "\n").encode()
    with path.open("xb") as output:
        output.write(encoded)


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Repeated passport key")
    return result


def read_inventory(path: Path) -> list[str]:
    if path.is_symlink():
        raise ValueError("Passports must not be symbolic links")
    if path.is_dir():
        return export_workspace(path)["packages"]
    if not path.is_file():
        raise ValueError("Choose an existing workspace or a regular passport file")
    with path.open("rb") as stream:
        raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("Passport exceeds 128 KiB")
    try:
        data = json.loads(raw, object_pairs_hook=_unique)
    except RecursionError:
        raise ValueError("Excessive nesting in passport") from None
    if (
        not isinstance(data, dict)
        or set(data) != {"format", "packages"}
        or data["format"] != FORMAT
    ):
        raise ValueError("Expected a ForgePassport v1 inventory")
    return _validate(data["packages"])


def diff(before: Path, after: Path) -> dict:
    old = set(read_inventory(before))
    new = set(read_inventory(after))
    groups = {
        "added": sorted(new - old),
        "removed": sorted(old - new),
        "unchanged": sorted(old & new),
    }
    return {**groups, "counts": {key: len(items) for key, items in groups.items()}}


def _apt_observation(package: str) -> tuple[str, str | None]:
    # Only called with reviewed constants. Disable cache files and never refresh apt.
    try:
        result = subprocess.run(
            [
                "/usr/bin/apt-cache",
                "-o",
                "Dir::Cache::pkgcache=",
                "-o",
                "Dir::Cache::srcpkgcache=",
                "policy",
                package,
            ],
            capture_output=True,
            text=True,
            timeout=6,
            check=False,
            env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"},
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return "unknown", None
    if result.returncode or result.stderr.strip():
        return "unknown", None
    match = re.search(
        r"(?m)^[ \t]*Candidate: ([0-9a-zA-Z.+:~_-]+)[ \t]*$", result.stdout
    )
    if match:
        return "local-candidate", match.group(1)
    if "Candidate: (none)" in result.stdout:
        return "no-local-candidate", None
    return "unknown", None


def compare(references: list[str], distro: str | None) -> dict:
    host = host_id()
    target = host if distro is None else distro.lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,63}", target):
        raise ValueError("Use a Linux distribution ID such as debian or ubuntu")
    local_apt = target == host and target in {"ubuntu", "debian"}
    mappings = reviewed(target)
    identities = _validate(references)
    local_fedora = target == host == "fedora"
    candidates = {}
    if local_fedora:
        candidates = fedora_inventory.observe(
            tuple(mappings[i].package for i in identities if i in mappings)
        )
    entries = []
    for identity in identities:
        source = parse_source_qualified_reference(identity)
        mapping = mappings.get(identity)
        package = mapping.package if mapping else None
        if target in ARCH_IDS:
            # Even a native inventory might include a retired or unknown name.
            package = source.name
        status = (
            "review"
            if not package
            else "direct"
            if source.name == package
            else "equivalent"
        )
        availability, version = (
            _apt_observation(package) if package and local_apt else ("unknown", None)
        )
        if package in candidates:
            availability, version = "local-candidate", candidates[package]
        entries.append(
            {
                "reference": identity,
                "package": package,
                "status": status,
                "availability": availability,
                "version": version,
                "official_url": mapping.official_url if mapping else None,
                "review_date": mapping.review_date if mapping else None,
                "split_note": mapping.split_note if mapping else None,
            }
        )
    mapped = sum(entry["status"] != "review" for entry in entries)
    return {
        "target": target,
        "total": len(entries),
        "mapped": mapped,
        "review": len(entries) - mapped,
        "entries": entries,
        "basis": "mapping and local APT metadata"
        if local_apt
        else "mapping and local DNF5 metadata"
        if local_fedora
        else "offline name mapping",
        "note": (
            f"{mapped}/{len(entries)} mapped. Check package sources and versions before use. "
            "Local metadata may be stale. Installation and runtime were not tested."
        ),
    }

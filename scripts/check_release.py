#!/usr/bin/env python3
"""Fail when release metadata or bundled datasets drift out of agreement."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tarfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_MODULE = "blackforge"


def validate_membership(
    active: set[str], evidence: set[str], retired: set[str]
) -> None:
    """Require explicit evidence for active tools; retain only known retirements."""

    missing = sorted(active - evidence)
    extra = sorted(evidence - active - retired)
    if missing or extra:
        raise ValueError(
            f"Maintenance/catalog mismatch: missing={missing[:10]!r}, "
            f"extra={extra[:10]!r}"
        )


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    github_tag = (
        os.environ.get("GITHUB_REF_NAME")
        if os.environ.get("GITHUB_REF_TYPE") == "tag"
        else None
    )
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tag",
        default=github_tag,
        help="release tag to bind to the package version (for example v0.3.0)",
    )
    parser.add_argument(
        "--archive",
        type=Path,
        help="verify the reproducible source archive and its PKGBUILD checksum",
    )
    parser.add_argument(
        "--bundle",
        type=Path,
        help="verify the final release directory, checksums, and CycloneDX hashes",
    )
    return parser.parse_args(argv)


def _project_field(project_text: str, field: str) -> str:
    match = re.search(
        rf'(?ms)^\[project\]\s+.*?^{re.escape(field)}\s*=\s*"([^"]+)"',
        project_text,
    )
    return match.group(1) if match else ""


def _shell_scalar(text: str, name: str) -> str:
    match = re.search(
        rf"(?m)^{re.escape(name)}=(?:'([^']*)'|\"([^\"]*)\"|([^\s#]+))\s*$",
        text,
    )
    if match is None:
        return ""
    return next((value for value in match.groups() if value is not None), "")


def _source_value(pkgbuild: str) -> str:
    match = re.search(
        r"""(?mx)^source=\(\s*(?:'([^']+)'|"([^"]+)"|([^\s)]+))\s*\)$""",
        pkgbuild,
    )
    if match is None:
        return ""
    return next((value for value in match.groups() if value is not None), "")


def _release_source_files() -> dict[str, Path]:
    paths = [
        ROOT / "LICENSE",
        ROOT / "README.md",
        ROOT / "pyproject.toml",
        ROOT / "docs" / "blackforge.1",
        ROOT / "packaging" / "systemd" / "blackforge-update.service",
        ROOT / "packaging" / "systemd" / "blackforge-update.timer",
        ROOT / "packaging" / "systemd" / "blackforge.tmpfiles",
        *sorted((ROOT / "src" / PACKAGE_MODULE).rglob("*.py")),
        *sorted((ROOT / "src" / PACKAGE_MODULE / "data").glob("*.json")),
    ]
    missing = [str(path.relative_to(ROOT)) for path in paths if not path.is_file()]
    if missing:
        raise SystemExit(f"Release source file is missing: {missing[0]}")
    return {path.relative_to(ROOT).as_posix(): path for path in paths}


def _member_bytes(
    source_archive: tarfile.TarFile,
    members: dict[str, tarfile.TarInfo],
    relative: str,
) -> bytes:
    member = source_archive.extractfile(members[relative])
    if member is None:
        raise SystemExit(f"Native Arch source archive cannot read {relative}")
    return member.read()


def _validate_archive(
    archive: Path,
    *,
    archive_prefix: str,
) -> None:
    source_files = _release_source_files()
    try:
        with tarfile.open(archive, mode="r:gz") as source_archive:
            members = source_archive.getmembers()
            names = [member.name.rstrip("/") for member in members]
            if len(names) != len(set(names)):
                raise SystemExit("Native Arch source archive has duplicate members")
            for member, name in zip(members, names, strict=True):
                path = PurePosixPath(name)
                if (
                    path.is_absolute()
                    or ".." in path.parts
                    or not (member.isfile() or member.isdir())
                    or not (
                        name == archive_prefix or name.startswith(f"{archive_prefix}/")
                    )
                ):
                    raise SystemExit(
                        f"Native Arch source archive has an unsafe member: {name}"
                    )
            file_members = {
                name.removeprefix(f"{archive_prefix}/"): member
                for member, name in zip(members, names, strict=True)
                if member.isfile()
            }
            missing = sorted(set(source_files) - set(file_members))
            if missing:
                raise SystemExit(f"Native Arch source archive is missing {missing[0]}")
            for relative, source_path in source_files.items():
                archive_bytes = _member_bytes(
                    source_archive,
                    file_members,
                    relative,
                )
                source_bytes = source_path.read_bytes()
                if archive_bytes.replace(b"\r\n", b"\n") != source_bytes.replace(
                    b"\r\n", b"\n"
                ):
                    raise SystemExit(
                        f"Native Arch source archive is stale for {relative}"
                    )
            excluded_roots = {
                ".github",
                "community",
                "reports",
                "scripts",
                "site",
                "tests",
            }
            leaked = sorted(
                name
                for name in file_members
                if PurePosixPath(name).parts[0] in excluded_roots
            )
            if leaked:
                raise SystemExit(
                    f"Native Arch source archive includes export-ignored {leaked[0]}"
                )
    except tarfile.TarError as exc:
        raise SystemExit(f"Native Arch source archive is invalid: {exc}") from exc


def _validate_tag(tag: str | None, version: str) -> None:
    if tag is None:
        return
    expected = f"v{version}"
    if tag != expected:
        raise SystemExit(
            f"Release tag {tag!r} does not match package version {version!r}; "
            f"expected {expected!r}"
        )
    notes = ROOT / "docs" / "releases" / f"{tag}.md"
    if not notes.is_file() or not notes.read_text(encoding="utf-8").strip():
        raise SystemExit(f"Release notes are missing or empty: {notes}")


def _validate_bundle(bundle: Path, version: str) -> None:
    root = bundle.resolve()
    expected = {
        f"blackforge_cli-{version}.tar.gz",
        f"blackforge_cli-{version}-py3-none-any.whl",
        f"blackforge-{version}-1-any.pkg.tar.zst",
        f"blackforge-{version}.cdx.json",
        "blackforge-PKGBUILD",
        "blackforge.SRCINFO",
        "blackforge-bin-PKGBUILD",
        "blackforge-bin.SRCINFO",
        "RELEASE_NOTES.md",
        "SHA256SUMS",
    }
    if not root.is_dir() or root.is_symlink():
        raise SystemExit(f"Release bundle is missing or unsafe: {bundle}")
    actual_names = {path.name for path in root.iterdir() if path.is_file()}
    missing = sorted(expected - actual_names)
    extra = sorted(actual_names - expected)
    if missing or extra:
        raise SystemExit(
            f"Release bundle contents differ: missing={missing}, extra={extra}"
        )
    checksum_file = root / "SHA256SUMS"
    checksums: dict[str, str] = {}
    for line in checksum_file.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([A-Za-z0-9._+-]+)", line)
        if match is None or match.group(2) in checksums:
            raise SystemExit("Release SHA256SUMS has an invalid or duplicate row")
        checksums[match.group(2)] = match.group(1)
    checksummed = {name for name in expected if name.startswith("blackforge")}
    if set(checksums) != checksummed:
        raise SystemExit("Release SHA256SUMS does not cover the exact release assets")
    for name, expected_digest in checksums.items():
        actual_digest = hashlib.sha256((root / name).read_bytes()).hexdigest()
        if actual_digest != expected_digest:
            raise SystemExit(f"Release checksum mismatch: {name}")
    native_name = f"blackforge-{version}-1-any.pkg.tar.zst"
    native_digest = checksums[native_name]
    binary_pkgbuild = (root / "blackforge-bin-PKGBUILD").read_text(
        encoding="utf-8"
    )
    binary_srcinfo = (root / "blackforge-bin.SRCINFO").read_text(
        encoding="utf-8"
    )
    if f"sha256sums=('{native_digest}')" not in binary_pkgbuild:
        raise SystemExit(
            "Binary AUR PKGBUILD does not match the native release package"
        )
    if f"sha256sums = {native_digest}" not in binary_srcinfo:
        raise SystemExit(
            "Binary AUR .SRCINFO does not match the native release package"
        )
    sbom_path = root / f"blackforge-{version}.cdx.json"
    try:
        sbom = json.loads(sbom_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"Release SBOM is unreadable: {exc}") from exc
    if not isinstance(sbom, dict) or sbom.get("bomFormat") != "CycloneDX":
        raise SystemExit("Release SBOM is not CycloneDX")
    component_hashes: dict[str, str] = {}
    for component in sbom.get("components", []):
        if not isinstance(component, dict):
            continue
        hashes = component.get("hashes")
        if (
            isinstance(hashes, list)
            and hashes
            and isinstance(hashes[0], dict)
            and hashes[0].get("alg") == "SHA-256"
        ):
            component_hashes[str(component.get("name"))] = str(
                hashes[0].get("content")
            )
    core_assets = {
        f"blackforge_cli-{version}.tar.gz",
        f"blackforge_cli-{version}-py3-none-any.whl",
        f"blackforge-{version}-1-any.pkg.tar.zst",
    }
    for name in core_assets:
        if component_hashes.get(name) != checksums[name]:
            raise SystemExit(f"Release SBOM checksum mismatch: {name}")


def main(argv: list[str] | None = None) -> int:
    args = _arguments(argv)
    sys.path.insert(0, str(ROOT / "src"))

    from blackforge import __version__
    from blackforge.catalog import bundled_catalog
    from blackforge.community import bundled_community_presets
    from blackforge.maintenance import load_bundled_maintenance
    from blackforge.presets import bundled_presets
    from blackforge.sources import (
        V05_ARCH_TOOLS,
        V06_ARCH_ADDITIONS,
        bundled_arch_catalog,
    )

    ci_workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )
    for required in (
        "  arch-first-run:",
        "  arch-transaction-safety:",
        "container: archlinux:base-devel",
        "systemd-tmpfiles --create",
        "--dry-run install blackarch:amass",
        "scripts/check_transaction_safety.py",
    ):
        if required not in ci_workflow:
            raise SystemExit(f"CI is missing the required first-run gate: {required}")

    release_workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(
        encoding="utf-8"
    )
    for required in (
        "  catalog-freshness:",
        "  native-first-run:",
        "  native-transaction-safety:",
        "scripts/update_arch_catalog.py --check --verify-live",
        "scripts/check_transaction_safety.py",
        "needs: [prepare, catalog-freshness, native-first-run, native-transaction-safety, bundle]",
    ):
        if required not in release_workflow:
            raise SystemExit(f"Release workflow is missing a v0.6 gate: {required}")

    project_text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    project_version = _project_field(project_text, "version")
    project_name = _project_field(project_text, "name")
    pkgbuild = (ROOT / "packaging" / "arch" / "PKGBUILD").read_text(encoding="utf-8")
    pkgbuild_version = _shell_scalar(pkgbuild, "pkgver")
    python_name = _shell_scalar(pkgbuild, "_python_name")
    versions = {
        "Python package": __version__,
        "pyproject.toml": project_version,
        "PKGBUILD": pkgbuild_version,
    }
    if len(set(versions.values())) != 1:
        for source, version in versions.items():
            print(f"{source}: {version}", file=sys.stderr)
        raise SystemExit("Release versions do not match")
    expected_python_name = re.sub(r"[-_.]+", "_", project_name).casefold()
    if not project_name or python_name != expected_python_name:
        raise SystemExit(
            "PKGBUILD _python_name does not match the Python distribution: "
            f"{python_name!r} != {expected_python_name!r}"
        )
    _validate_tag(args.tag, __version__)

    source_value = _source_value(pkgbuild)
    expanded_source = source_value.replace("${_python_name}", python_name).replace(
        "${pkgver}", __version__
    )
    archive_name = f"{python_name}-{__version__}.tar.gz"
    expected_source = (
        f"{archive_name}::${{url}}/releases/download/v{__version__}/{archive_name}"
    )
    if expanded_source != expected_source:
        raise SystemExit(
            "PKGBUILD source does not identify the native release archive: "
            f"{expanded_source!r} != {expected_source!r}"
        )
    checksum_match = re.search(
        r"(?m)^sha256sums=\('([0-9a-f]{64})'\)$",
        pkgbuild,
    )
    if checksum_match is None:
        raise SystemExit("The native Arch source archive checksum is missing")
    if args.archive is not None:
        archive = args.archive.resolve()
        if not archive.is_file() or archive.is_symlink():
            raise SystemExit(f"Release source archive is missing: {archive}")
        actual_checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
        if actual_checksum != checksum_match.group(1):
            raise SystemExit(f"PKGBUILD archive checksum mismatch: {actual_checksum}")
        _validate_archive(
            archive,
            archive_prefix=f"{python_name}-{__version__}",
        )
    if args.bundle is not None:
        _validate_bundle(args.bundle, __version__)

    catalog = bundled_catalog()
    maintenance = load_bundled_maintenance(required=True)
    catalog_names = set(catalog.by_name)
    maintenance_names = set(maintenance.records)
    retired_names = {
        str(event["name"])
        for event in catalog.retirement_history
        if event["returned_at"] is None
    }
    try:
        validate_membership(catalog_names, maintenance_names, retired_names)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    arch = bundled_arch_catalog()
    expected_arch_names = tuple(sorted((*V05_ARCH_TOOLS, *V06_ARCH_ADDITIONS)))
    actual_arch_names = tuple(tool.name for tool in arch.tools)
    if actual_arch_names != expected_arch_names or len(actual_arch_names) != 17:
        raise SystemExit(
            "Reviewed official-Arch catalog is not the exact v0.6 10+7 set: "
            f"{actual_arch_names!r}"
        )
    presets = bundled_presets()
    community = bundled_community_presets()
    print(
        f"Release {__version__}: {len(catalog.tools)} BlackArch tools, "
        f"{len(maintenance.records)} maintenance records, "
        f"{len(arch.tools)} curated Arch tools, {len(presets)} collections, "
        f"{len(community)} reviewed community presets"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

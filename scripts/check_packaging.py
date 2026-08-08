#!/usr/bin/env python3
"""Validate BlackForge Arch and AUR package policy without sourcing shell code."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

OWNER = "@johnnypatty"
OWNER_EMAIL = "126328003+johnnypatty@users.noreply.github.com"
SHA256 = re.compile(r"(?m)^sha256sums=\('([0-9a-f]{64})'\)$")


def _scalar(text: str, name: str) -> str:
    match = re.search(
        rf"(?m)^{re.escape(name)}=(?:'([^']*)'|\"([^\"]*)\"|([^\s#]+))\s*$",
        text,
    )
    if match is None:
        return ""
    return next(value for value in match.groups() if value is not None)


def validate_packaging(root: Path, version: str) -> list[str]:
    errors: list[str] = []
    recipes = {
        "blackforge": root / "packaging/aur/blackforge/PKGBUILD",
        "blackforge-bin": root / "packaging/aur/blackforge-bin/PKGBUILD",
    }
    for package, path in recipes.items():
        try:
            text = path.read_text(encoding="utf-8")
            srcinfo = path.with_name(".SRCINFO").read_text(encoding="utf-8")
            package_license = path.with_name("LICENSE").read_text(encoding="utf-8")
        except OSError as exc:
            errors.append(f"{package}: missing package metadata: {exc}")
            continue
        if "Zero-Clause BSD" not in package_license:
            errors.append(f"{package}: AUR packaging license is not 0BSD")
        if OWNER not in text or OWNER_EMAIL not in text:
            errors.append(f"{package}: owner credit is missing")
        if _scalar(text, "pkgname") != package:
            errors.append(f"{package}: pkgname does not match its directory")
        if _scalar(text, "pkgver") != version:
            errors.append(f"{package}: pkgver does not match {version}")
        checksum = SHA256.search(text)
        if checksum is None or checksum.group(1) == "0" * 64:
            errors.append(f"{package}: exact SHA-256 is missing")
        lowered = text.casefold()
        for forbidden in ("install=", "systemctl enable", "sha256sums=('skip')"):
            if forbidden in lowered:
                errors.append(f"{package}: forbidden recipe content: {forbidden}")
        for expected in (
            f"pkgbase = {package}",
            f"pkgname = {package}",
            f"pkgver = {version}",
            "pkgrel = 1",
        ):
            if expected not in srcinfo:
                errors.append(f"{package}: .SRCINFO is missing {expected!r}")
    attributes = (root / ".gitattributes").read_text(encoding="utf-8")
    if "/packaging/aur export-ignore" not in attributes:
        errors.append("AUR recipes must be excluded from the source archive")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    errors = validate_packaging(root, args.version)
    if errors:
        for value in errors:
            print(value)
        return 1
    print(f"Validated AUR-ready BlackForge {args.version} packaging")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

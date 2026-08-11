#!/usr/bin/env python3
"""Bind binary AUR metadata to the exact native release package."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import tempfile
from pathlib import Path

PKGBUILD_SUM = re.compile(r"(?m)^sha256sums=\('[0-9a-f]{64}'\)$")
SRCINFO_SUM = re.compile(r"(?m)^(\s*sha256sums = )[0-9a-f]{64}$")


class BinaryAurError(RuntimeError):
    pass


def render_binary_aur_metadata(
    package: Path,
    pkgbuild_template: str,
    srcinfo_template: str,
) -> tuple[str, str]:
    if package.is_symlink() or not package.is_file():
        raise BinaryAurError(f"Native package is missing or unsafe: {package}")
    digest = hashlib.sha256(package.read_bytes()).hexdigest()
    pkgbuild, pkgbuild_count = PKGBUILD_SUM.subn(
        f"sha256sums=('{digest}')",
        pkgbuild_template,
    )
    srcinfo, srcinfo_count = SRCINFO_SUM.subn(
        rf"\g<1>{digest}",
        srcinfo_template,
    )
    if pkgbuild_count != 1 or srcinfo_count != 1:
        raise BinaryAurError(
            "Binary AUR templates must each contain exactly one SHA-256 row"
        )
    return pkgbuild, srcinfo


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        dir=path.parent,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
    except BaseException:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise


def _arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", required=True, type=Path)
    parser.add_argument("--pkgbuild-template", required=True, type=Path)
    parser.add_argument("--srcinfo-template", required=True, type=Path)
    parser.add_argument("--pkgbuild-output", required=True, type=Path)
    parser.add_argument("--srcinfo-output", required=True, type=Path)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _arguments(argv)
    pkgbuild, srcinfo = render_binary_aur_metadata(
        args.package,
        args.pkgbuild_template.read_text(encoding="utf-8"),
        args.srcinfo_template.read_text(encoding="utf-8"),
    )
    _atomic_write(args.pkgbuild_output, pkgbuild)
    _atomic_write(args.srcinfo_output, srcinfo)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (BinaryAurError, OSError) as exc:
        print(f"binary AUR metadata: {exc}", file=os.sys.stderr)
        raise SystemExit(1) from exc

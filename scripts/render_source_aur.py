#!/usr/bin/env python3
"""Bind a development source AUR recipe to its exact candidate archive."""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import tempfile
from pathlib import Path


class SourceAurError(RuntimeError):
    pass


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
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


def _one_line(template: str, key: str, expression: str, label: str) -> str:
    selector = re.escape(key)
    if key in {"sha256sums", "source"}:
        selector += r"(?:_[A-Za-z0-9_]+)?"
    rows = re.findall(rf"(?m)^[ \t]*{selector}\b[^\n]*$", template)
    if len(rows) != 1 or re.fullmatch(expression, rows[0]) is None:
        raise SourceAurError(f"{label} must contain exactly one valid {key} row")
    return rows[0]


def render_source_aur_metadata(
    archive: Path,
    pkgbuild: str,
    srcinfo: str,
) -> tuple[str, str]:
    if archive.is_symlink() or not archive.is_file():
        raise SourceAurError(f"Source archive is missing or unsafe: {archive}")

    version_row = _one_line(pkgbuild, "pkgver", r"pkgver=[0-9]+(?:\.[0-9]+)*", "PKGBUILD")
    version = version_row.removeprefix("pkgver=")
    if archive.name != f"blackforge_cli-{version}.tar.gz":
        raise SourceAurError("Source archive identity does not match PKGBUILD pkgver")
    _one_line(
        pkgbuild,
        "source",
        r'source=\("blackforge_cli-\$\{pkgver\}\.tar\.gz::\$\{url\}/releases/download/v\$\{pkgver\}/blackforge_cli-\$\{pkgver\}\.tar\.gz"\)',
        "PKGBUILD",
    )
    url_row = _one_line(pkgbuild, "url", r"url='https://[^']+'", "PKGBUILD")
    url = url_row[len("url='") : -1]
    _one_line(srcinfo, "pkgver", rf"[ \t]*pkgver = {re.escape(version)}", ".SRCINFO")
    _one_line(srcinfo, "url", rf"[ \t]*url = {re.escape(url)}", ".SRCINFO")
    _one_line(
        srcinfo,
        "source",
        rf"[ \t]*source = blackforge_cli-{re.escape(version)}\.tar\.gz::{re.escape(url)}/releases/download/v{re.escape(version)}/blackforge_cli-{re.escape(version)}\.tar\.gz",
        ".SRCINFO",
    )
    pkgbuild_sum = _one_line(
        pkgbuild, "sha256sums", r"sha256sums=\('[0-9a-f]{64}'\)", "PKGBUILD"
    )
    srcinfo_sum = _one_line(
        srcinfo, "sha256sums", r"\s*sha256sums = [0-9a-f]{64}", ".SRCINFO"
    )
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    return (
        re.sub(
            rf"(?m)^{re.escape(pkgbuild_sum)}$",
            f"sha256sums=('{digest}')",
            pkgbuild,
            count=1,
        ),
        re.sub(
            rf"(?m)^{re.escape(srcinfo_sum)}$",
            f"\tsha256sums = {digest}",
            srcinfo,
            count=1,
        ),
    )


def _arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--pkgbuild-template", required=True, type=Path)
    parser.add_argument("--srcinfo-template", required=True, type=Path)
    parser.add_argument("--pkgbuild-output", required=True, type=Path)
    parser.add_argument("--srcinfo-output", required=True, type=Path)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _arguments(argv)
    pkgbuild, srcinfo = render_source_aur_metadata(
        args.archive,
        args.pkgbuild_template.read_text(encoding="utf-8"),
        args.srcinfo_template.read_text(encoding="utf-8"),
    )
    _atomic_write(args.pkgbuild_output, pkgbuild)
    _atomic_write(args.srcinfo_output, srcinfo)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (SourceAurError, OSError) as exc:
        print(f"source AUR metadata: {exc}", file=os.sys.stderr)
        raise SystemExit(1) from exc

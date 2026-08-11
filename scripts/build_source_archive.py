#!/usr/bin/env python3
"""Build BlackForge's release source archive byte-for-byte reproducibly."""

from __future__ import annotations

import argparse
import binascii
import io
import os
import struct
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import BinaryIO

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED_TREES = (
    ".github",
    "community",
    "docs/releases",
    "packaging/arch",
    "packaging/aur",
    "reports",
    "scripts",
    "site",
    "tests",
)
EXCLUDED_FILES = frozenset({"CONTRIBUTING.md", "SECURITY.md"})
MAX_STORED_BLOCK = 65_535


class SourceArchiveError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class GitEntry:
    mode: str
    object_id: str
    path: PurePosixPath


def _run_git(*args: str, binary: bool = False) -> bytes | str:
    result = subprocess.run(
        ["git", "-c", f"safe.directory={ROOT}", *args],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=not binary,
        timeout=60,
    )
    if result.returncode != 0:
        stderr = result.stderr if isinstance(result.stderr, str) else result.stderr.decode()
        raise SourceArchiveError(stderr.strip() or f"git {args[0]} failed")
    return result.stdout


def _is_excluded(path: PurePosixPath) -> bool:
    value = path.as_posix()
    if value in EXCLUDED_FILES:
        return True
    return any(value == root or value.startswith(f"{root}/") for root in EXCLUDED_TREES)


def _git_entries(tree: str) -> tuple[GitEntry, ...]:
    raw = _run_git("ls-tree", "-r", "-z", "--full-tree", tree, binary=True)
    assert isinstance(raw, bytes)
    entries: list[GitEntry] = []
    for record in raw.rstrip(b"\0").split(b"\0"):
        if not record:
            continue
        metadata, raw_path = record.split(b"\t", 1)
        mode, object_type, object_id = metadata.decode("ascii").split()
        if object_type != "blob":
            raise SourceArchiveError(f"Unsupported Git object type: {object_type}")
        path = PurePosixPath(raw_path.decode("utf-8", errors="strict"))
        if path.is_absolute() or ".." in path.parts:
            raise SourceArchiveError(f"Unsafe Git path: {path}")
        if not _is_excluded(path):
            entries.append(GitEntry(mode=mode, object_id=object_id, path=path))
    return tuple(sorted(entries, key=lambda item: item.path.as_posix()))


def _blob(object_id: str) -> bytes:
    value = _run_git("cat-file", "blob", object_id, binary=True)
    assert isinstance(value, bytes)
    return value


def _tar_info(name: str, *, mode: int, mtime: int) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.mode = mode
    info.mtime = mtime
    info.uid = 0
    info.gid = 0
    info.uname = "root"
    info.gname = "root"
    return info


def _tar_bytes(tree: str, *, prefix: str, mtime: int) -> bytes:
    clean_prefix = prefix.rstrip("/")
    prefix_path = PurePosixPath(clean_prefix)
    if not clean_prefix or prefix_path.is_absolute() or ".." in prefix_path.parts:
        raise SourceArchiveError("Archive prefix must be a safe relative directory")
    entries = _git_entries(tree)
    if not entries:
        raise SourceArchiveError("Git tree contains no release source files")

    directories = {clean_prefix}
    for entry in entries:
        parent = PurePosixPath(clean_prefix) / entry.path.parent
        while parent.as_posix() != ".":
            directories.add(parent.as_posix())
            if parent.as_posix() == clean_prefix:
                break
            parent = parent.parent

    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for directory in sorted(directories, key=lambda value: (value.count("/"), value)):
            info = _tar_info(f"{directory}/", mode=0o755, mtime=mtime)
            info.type = tarfile.DIRTYPE
            archive.addfile(info)
        for entry in entries:
            name = f"{clean_prefix}/{entry.path.as_posix()}"
            content = _blob(entry.object_id)
            if entry.mode == "120000":
                info = _tar_info(name, mode=0o777, mtime=mtime)
                info.type = tarfile.SYMTYPE
                info.linkname = content.decode("utf-8", errors="strict")
                archive.addfile(info)
                continue
            if entry.mode not in {"100644", "100755"}:
                raise SourceArchiveError(f"Unsupported Git mode {entry.mode}: {entry.path}")
            info = _tar_info(
                name,
                mode=0o755 if entry.mode == "100755" else 0o644,
                mtime=mtime,
            )
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return output.getvalue()


def _write_stored_gzip(stream: BinaryIO, content: bytes, *, mtime: int) -> None:
    stream.write(struct.pack("<BBBBLBB", 0x1F, 0x8B, 8, 0, mtime, 0, 255))
    for offset in range(0, len(content), MAX_STORED_BLOCK):
        block = content[offset : offset + MAX_STORED_BLOCK]
        final = offset + len(block) == len(content)
        stream.write(b"\x01" if final else b"\x00")
        stream.write(struct.pack("<HH", len(block), 0xFFFF ^ len(block)))
        stream.write(block)
    stream.write(struct.pack("<LL", binascii.crc32(content), len(content) & 0xFFFFFFFF))


def build_source_archive(
    tree: str,
    output: Path,
    *,
    prefix: str,
    mtime: int,
) -> None:
    if not 0 <= mtime <= 0xFFFFFFFF:
        raise SourceArchiveError("mtime must fit in the gzip header")
    output.parent.mkdir(parents=True, exist_ok=True)
    tar_content = _tar_bytes(tree, prefix=prefix, mtime=mtime)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{output.name}.",
        dir=output.parent,
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            _write_stored_gzip(stream, tar_content, mtime=mtime)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, output)
    except BaseException:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise


def _arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree", required=True)
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--mtime", required=True, type=int)
    parser.add_argument("--output", required=True, type=Path)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _arguments(argv)
    build_source_archive(
        args.tree,
        args.output.absolute(),
        prefix=args.prefix,
        mtime=args.mtime,
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SourceArchiveError as exc:
        print(f"source archive: {exc}", file=os.sys.stderr)
        raise SystemExit(1) from exc

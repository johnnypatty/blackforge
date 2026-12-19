#!/usr/bin/env -S python3 -I
"""Copied verbatim to launcher.py. This reader must remain standalone."""

from __future__ import annotations

import json
import os
import re
import stat
import sys
from pathlib import Path

LEGACY = "legacy-v1"
V1 = "blackforge-user-install-v1"
V2 = "blackforge-user-install-v2"
RECEIPT_FIELDS = {
    "schema_version",
    "selection",
    "version",
    "artifact_sha256",
    "verification",
    "predecessor",
    "integrations",
}


class AppStateError(RuntimeError):
    """The selected installation cannot safely be used."""


def check_path(path: Path) -> None:
    if not path.is_absolute() or ".." in path.parts or path.parent == path:
        raise AppStateError(f"Unsafe application path: {path}")
    for parent in path.parents:
        if parent.is_symlink():
            raise AppStateError(f"Refusing symbolic-link directory: {parent}")


def owned(path: Path, *, directory: bool = False) -> None:
    check_path(path)
    try:
        info = path.lstat()
    except OSError as exc:
        raise AppStateError(f"Missing or inaccessible app state: {path}") from exc
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or (not directory and info.st_nlink != 1):
        raise AppStateError(f"Unsafe app state or symbolic link: {path}")
    if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o022):
        raise AppStateError(f"Unsafe app state owner or permissions: {path}")


def marker_version(root: Path) -> str:
    owned(root, directory=True)
    file = root / ".blackforge-install"
    owned(file)
    try:
        value = file.read_text(encoding="utf-8").removesuffix("\n")
    except (OSError, UnicodeError) as exc:
        raise AppStateError("Unreadable BlackForge install marker") from exc
    if value not in (V1, V2):
        raise AppStateError(f"Not a BlackForge-owned installation: {root}")
    return value


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise AppStateError("Duplicate app state field")
    return result


def _read(file: Path, fields: set[str]) -> dict:
    owned(file)
    try:
        data = json.loads(file.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    except (ValueError, RecursionError, OSError) as exc:
        raise AppStateError(f"Cannot read app state: {file}") from exc
    if not isinstance(data, dict) or data.keys() != fields:
        raise AppStateError(f"Unexpected app state fields: {file}")
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise AppStateError(f"Unsupported app state schema: {file}")
    return data


def selection_id(value: object) -> str:
    if not isinstance(value, str) or not (
        value == LEGACY or re.fullmatch("[0-9a-f]{32}", value)
    ):
        raise AppStateError("Invalid app generation identity")
    return value


def _digest(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{64}", value))


def _validate_inventory(items: object) -> None:
    if not isinstance(items, list):
        raise AppStateError("Invalid app integrations")
    seen = set()
    for entry in items:
        if not isinstance(entry, dict) or entry.keys() != {"path", "digest", "kind"}:
            raise AppStateError("Invalid integration record")
        path, kind = entry["path"], entry["kind"]
        if (
            not isinstance(path, str)
            or "\0" in path
            or not Path(path).is_absolute()
            or ".." in Path(path).parts
            or kind not in ("bash", "zsh", "fish", "man", "launcher")
            or kind in seen
            or not _digest(entry["digest"])
        ):
            raise AppStateError("Invalid app integration path, kind or digest")
        seen.add(kind)


def validate_receipt(data: dict, selection: str) -> None:
    if (
        data.keys() != RECEIPT_FIELDS
        or type(data["schema_version"]) is not int
        or data["schema_version"] != 1
        or data["selection"] != selection
    ):
        raise AppStateError("Invalid app receipt identity")
    previous = data["predecessor"]
    if previous is not None and (
        selection_id(previous) == selection or selection == LEGACY
    ):
        raise AppStateError("Invalid app predecessor")
    if not isinstance(data["version"], str) or not re.fullmatch(
        r"[0-9]+\.[0-9]+\.[0-9]+", data["version"]
    ):
        raise AppStateError("Invalid app version")
    verification, digest = data["verification"], data["artifact_sha256"]
    if selection == LEGACY:
        if verification != "legacy-observed" or digest is not None:
            raise AppStateError("Invalid legacy observation")
    elif verification not in ("local-wheel-sha256", "release-sha256") or not _digest(
        digest
    ):
        raise AppStateError("Invalid app wheel verification")
    _validate_inventory(data["integrations"])


def generation_path(root: Path, selection: str) -> Path:
    return (
        root if selection_id(selection) == LEGACY else root / "generations" / selection
    )


def receipt_path(root: Path, selection: str) -> Path:
    return generation_path(root, selection) / (
        "legacy-receipt.json" if selection == LEGACY else "receipt.json"
    )


def interpreter_for(root: Path, selection: str) -> Path:
    directory = generation_path(root, selection)
    owned(root, directory=True)
    if selection != LEGACY:
        owned(directory.parent, directory=True)
        owned(directory, directory=True)
    venv = directory / "venv"
    owned(venv, directory=True)
    owned(venv / "pyvenv.cfg")
    owned(venv / "bin", directory=True)
    python = venv / "bin/python"
    if selection == LEGACY and python.is_symlink():
        try:
            target = python.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise AppStateError("Broken legacy Python link") from exc
        trusted = Path(sys.base_prefix) / "bin"
        if target.parent != trusted.resolve() or not re.fullmatch(
            r"python3(?:\.\d+)?t?", target.name
        ):
            raise AppStateError(
                "Legacy Python link does not point to the system Python"
            )
    else:
        owned(python)
    if not os.access(python, os.X_OK):
        raise AppStateError(f"App interpreter is not executable: {python}")
    return python


def completed(root: Path, selection: str) -> dict:
    interpreter_for(root, selection)
    receipt = _read(receipt_path(root, selection), RECEIPT_FIELDS)
    validate_receipt(receipt, selection)
    return receipt


def inspect_selection(root: Path) -> dict:
    marker = marker_version(root)
    pointer = _read(root / "current.json", {"schema_version", "selection"})
    if marker == V1 and pointer["selection"] != LEGACY:
        raise AppStateError("Incomplete legacy migration; rerun install.sh")
    return completed(root, selection_id(pointer["selection"]))


def selected_interpreter(root: Path) -> Path:
    return interpreter_for(root, inspect_selection(root)["selection"])


if __name__ == "__main__":
    try:
        interpreter = str(selected_interpreter(Path(__file__).resolve().parent))
        os.execv(interpreter, [interpreter, "-I", "-m", "blackforge", *sys.argv[1:]])
    except (AppStateError, OSError) as error:
        sys.exit(
            f"BlackForge: {error}. Inspect the installation before rerunning install.sh."
        )

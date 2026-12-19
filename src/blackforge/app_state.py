"""Owned user app state. The lifecycle lock is independent of package transactions."""

from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .app_launcher import (
    V1,
    AppStateError,
    check_path,
    completed,
    inspect_selection,
    interpreter_for,
    marker_version,
    owned,
    receipt_path,
    selected_interpreter,
    selection_id,
    validate_receipt,
)
from .storage import StorageError, atomic_write_json_durable, ensure_directory_durable

__all__ = [
    "AppPaths",
    "AppStateError",
    "app_lifecycle_lock",
    "inspect_selection",
    "require_running_app",
    "select_completed",
    "selected_interpreter",
    "user_app_paths",
    "write_receipt",
]


@dataclass(frozen=True)
class AppPaths:
    root: Path
    launcher: Path
    data_home: Path
    config_home: Path


def user_app_paths() -> AppPaths:
    home = Path(os.environ.get("HOME") or Path.home())
    data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    for path in (home, data, config):
        check_path(path)
        if path.is_symlink():
            raise AppStateError(f"Refusing symbolic-link directory: {path}")
    return AppPaths(data / "blackforge", home / ".local/bin/blackforge", data, config)


def require_running_app(paths: AppPaths) -> None:
    if not paths.root.exists():
        raise AppStateError(
            "Only install.sh user installations are supported. Use pacman or git for this installation."
        )
    if marker_version(paths.root) == V1:
        raise AppStateError(
            "Migrate the legacy installation with the staged install.sh first."
        )
    python = selected_interpreter(paths.root)
    check_path(paths.launcher)
    if (
        Path(sys.prefix) != python.parent.parent
        or Path(sys.executable) != python
        or not paths.launcher.is_symlink()
        or paths.launcher.readlink() != paths.root / "launcher.py"
    ):
        raise AppStateError(
            "Not running the selected user installation. Use pacman, git, or the owned launcher."
        )
    owned(paths.root / "launcher.py")


def _lock_file(path: Path) -> int:
    check_path(path)
    if path.exists() or path.is_symlink():
        owned(path)
    flags = (
        os.O_CREAT
        | os.O_RDWR
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    fd = os.open(path, flags, 0o600)
    try:
        owned(path)
        info = os.fstat(fd)
        if not os.path.samestat(info, path.lstat()) or info.st_size:
            raise AppStateError(f"Refusing unrelated app lock: {path}")
        try:
            if os.name == "posix":
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise AppStateError(
                "App lifecycle is busy. Wait for install/update to finish and retry."
            ) from exc
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def app_lifecycle_lock(paths: AppPaths):
    try:
        check_path(paths.data_home)
        ensure_directory_durable(paths.data_home)
        owned(paths.data_home, directory=True)
        fd = _lock_file(paths.data_home / ".blackforge-app.lock")
        try:
            yield
        finally:
            os.close(fd)  # flock and Windows byte locks are released on close.
    except (OSError, StorageError) as exc:
        raise AppStateError(f"Unable to change app state: {exc}") from exc


def write_receipt(root: Path, receipt: dict[str, object]) -> None:
    selection = selection_id(receipt.get("selection"))
    validate_receipt(receipt, selection)
    interpreter_for(root, selection)
    path = receipt_path(root, selection)
    if path.is_symlink() or path.exists():
        raise AppStateError(f"Refusing to overwrite an app receipt: {path}")
    atomic_write_json_durable(path, receipt)


def select_completed(root: Path, selection: str) -> None:
    completed(root, selection)
    path = root / "current.json"
    if path.is_symlink() or path.exists():
        owned(path)
    pointer = {"schema_version": 1, "selection": selection}
    try:
        atomic_write_json_durable(path, pointer)
    except (StorageError, OSError) as exc:
        if path.exists() and inspect_selection(root)["selection"] == selection:
            raise AppStateError(
                "Activation durability uncertain; inspect current.json before retrying."
            ) from exc
        raise AppStateError(
            "Activation failed. Selection unchanged; retry install.sh."
        ) from exc

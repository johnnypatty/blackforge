"""Build at a permanent path; current.json is the only activation boundary."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import uuid
from pathlib import Path

from .app_launcher import (
    V2,
    AppStateError,
    completed,
    interpreter_for,
    marker_version,
    owned,
)
from .app_state import (
    AppPaths,
    app_lifecycle_lock,
    inspect_selection,
    require_running_app,
    select_completed,
    write_receipt,
)
from .storage import StorageError, fsync_directory_durable


def run_step(step: str, args: list[str], timeout: int = 60) -> str:
    try:
        # Never let an inherited pip destination redirect a staged install.
        env = {k: v for k, v in os.environ.items() if not k.startswith("PIP_")}
        env["PIP_CONFIG_FILE"] = os.devnull
        env["XDG_CACHE_HOME"] = (
            os.devnull
        )  # no user catalog can shadow the bundled smoke check
        result = subprocess.run(
            args, timeout=timeout, capture_output=True, text=True, check=False, env=env
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as exc:
        raise AppStateError(f"Unable to complete {step}.") from exc
    if result.returncode:
        raise AppStateError(f"{step} failed (exit {result.returncode}).")
    return result.stdout.strip()


def distribution_version(python: Path) -> str:
    return run_step(
        "distribution version check",
        [
            str(python),
            "-I",
            "-c",
            "from importlib.metadata import version; print(version('blackforge-cli'))",
        ],
    )


def _build_candidate(
    paths: AppPaths, selection: str, wheel: Path, version: str
) -> None:
    venv = paths.root / "generations" / selection / "venv"
    run_step(
        "virtual environment creation",
        [sys.executable, "-I", "-m", "venv", "--copies", str(venv)],
        180,
    )
    python = interpreter_for(paths.root, selection)
    run_step(
        "verified wheel installation",
        [
            str(python),
            "-I",
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-index",
            "--no-deps",
            "--no-cache-dir",
            str(wheel),
        ],
        180,
    )
    actual = distribution_version(python)
    if actual != version:
        raise AppStateError(
            f"Installed version mismatch (expected {version!r}, got {actual!r})."
        )
    cli = [str(python), "-I", "-m", "blackforge"]
    run_step("help check", [*cli, "--help"])
    run_step("bundled catalog check", [*cli, "names", "--prefix", "amas"])


def _sync_tree(folder: Path) -> None:
    for item in folder.iterdir():
        if item.is_symlink():
            continue
        if item.is_dir():
            _sync_tree(item)
        elif item.is_file():
            with item.open("rb" if os.name == "posix" else "rb+") as stream:
                os.fsync(stream.fileno())
        else:
            raise AppStateError(f"Unexpected staged app file: {item}")
    fsync_directory_durable(folder)


def install_generation(
    paths: AppPaths,
    wheel: Path,
    *,
    version: str,
    artifact_sha256: str,
    verification: str,
    integrations: list[dict[str, object]] | None = None,
) -> dict:
    with app_lifecycle_lock(paths):
        if verification == "release-sha256":
            require_running_app(paths)
        return _install_generation_locked(
            paths,
            wheel,
            version=version,
            artifact_sha256=artifact_sha256,
            verification=verification,
            integrations=integrations,
        )


def _install_generation_locked(
    paths: AppPaths,
    wheel: Path,
    *,
    version: str,
    artifact_sha256: str,
    verification: str,
    integrations: list[dict[str, object]] | None = None,
) -> dict:
    root = paths.root
    if marker_version(root) != V2:
        raise AppStateError("Migrate the legacy installation with install.sh first.")
    pointer = root / "current.json"
    previous = (
        inspect_selection(root) if pointer.exists() or pointer.is_symlink() else {}
    )
    if (
        wheel.is_symlink()
        or hashlib.sha256(wheel.read_bytes()).hexdigest() != artifact_sha256
    ):
        raise AppStateError("Wheel checksum mismatch. No app changes made.")
    generations = root / "generations"
    generations.mkdir(mode=0o700, exist_ok=True)
    owned(generations, directory=True)
    selection = uuid.uuid4().hex
    candidate = generations / selection
    candidate.mkdir(mode=0o700)
    receipt = {
        "schema_version": 1,
        "selection": selection,
        "version": version,
        "artifact_sha256": artifact_sha256,
        "verification": verification,
        "predecessor": previous.get("selection"),
        "integrations": previous.get("integrations", [])
        if integrations is None
        else integrations,
    }
    try:
        _build_candidate(paths, selection, wheel, version)
        _sync_tree(candidate)
        fsync_directory_durable(generations)
        fsync_directory_durable(root)
        write_receipt(root, receipt)
    except (AppStateError, StorageError, OSError) as exc:
        raise AppStateError(
            f"{exc} Selection unchanged. Unselected candidate: {candidate}. Retry install.sh."
        ) from exc
    select_completed(root, selection)
    return receipt


def rollback_preview(paths: AppPaths) -> dict:
    current = inspect_selection(paths.root)
    previous = current["predecessor"]
    if previous is None:
        raise AppStateError(
            "No previous BlackForge app generation is available to roll back to."
        )
    target = completed(paths.root, previous)
    if target["predecessor"] == current["selection"]:
        raise AppStateError("Invalid app predecessor cycle.")
    return {
        "operation": "rollback",
        "from_selection": current["selection"],
        "to_selection": previous,
        "from_version": current["version"],
        "to_version": target["version"],
    }


def rollback_app(paths: AppPaths, *, expected: dict | None = None) -> dict:
    with app_lifecycle_lock(paths):
        change = rollback_preview(paths)
        if expected is not None and expected != change:
            raise AppStateError("App selection changed. Preview the rollback again.")
        python = interpreter_for(paths.root, change["to_selection"])
        if distribution_version(python) != change["to_version"]:
            raise AppStateError("Previous app version mismatch. Selection unchanged.")
        run_step("rollback help check", [str(python), "-I", "-m", "blackforge", "--help"])
        select_completed(paths.root, change["to_selection"])
        return change

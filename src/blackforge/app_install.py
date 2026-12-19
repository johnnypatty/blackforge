"""Source installer: migrate in place, then activate a verified local wheel."""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
import tempfile
import zipfile
from email.parser import BytesParser
from pathlib import Path

from . import app_launcher
from .app_generations import _install_generation_locked, distribution_version, run_step
from .app_launcher import (
    LEGACY,
    V1,
    V2,
    AppStateError,
    check_path,
    completed,
    inspect_selection,
    interpreter_for,
    marker_version,
    owned,
    receipt_path,
    selection_id,
)
from .app_state import (
    AppPaths,
    app_lifecycle_lock,
    select_completed,
    user_app_paths,
    write_receipt,
)
from .storage import ensure_directory_durable, fsync_directory_durable


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def wheel_version(wheel: Path) -> str:
    try:
        with zipfile.ZipFile(wheel) as archive:
            entries = [
                name
                for name in archive.namelist()
                if name.endswith(".dist-info/METADATA")
            ]
            if len(entries) != 1:
                raise AppStateError("Expected exactly one wheel distribution.")
            metadata = BytesParser().parsebytes(archive.read(entries[0]))
    except zipfile.BadZipFile as exc:
        raise AppStateError("Invalid local wheel.") from exc
    version = metadata.get("Version")
    if (
        metadata.get_all("Name") != ["blackforge-cli"]
        or not version
        or metadata.get_all("Version") != [version]
        or entries[0] != f"blackforge_cli-{version}.dist-info/METADATA"
        or wheel.name != f"blackforge_cli-{version}-py3-none-any.whl"
    ):
        raise AppStateError("Unexpected BlackForge wheel distribution or version.")
    return version


def build_wheel(source: Path, folder: Path) -> Path:
    print(
        "Building the local BlackForge wheel. pip may download isolated build dependencies.",
        flush=True,
    )
    project = folder / "source"
    project.mkdir()
    for name in ("pyproject.toml", "README.md", "LICENSE"):
        shutil.copyfile(source / name, project / name)
    shutil.copytree(
        source / "src/blackforge",
        project / "src/blackforge",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    run_step(
        "local wheel build (check pip and network availability)",
        [
            sys.executable,
            "-I",
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            "--disable-pip-version-check",
            "--wheel-dir",
            str(folder),
            str(project),
        ],
        300,
    )
    wheels = list(folder.glob("*.whl"))
    if len(wheels) != 1:
        raise AppStateError("Expected one BlackForge wheel.")
    return wheels[0]


def destinations(paths: AppPaths) -> dict[str, Path]:
    return {
        "launcher": paths.launcher,
        "bash": paths.data_home / "bash-completion/completions/blackforge",
        "zsh": paths.data_home / "zsh/site-functions/_blackforge",
        "fish": paths.config_home / "fish/completions/blackforge.fish",
        "man": paths.data_home / "man/man1/blackforge.1",
    }


def _contents(source: Path) -> dict[str, bytes]:
    from .completion import script

    return dict(
        launcher=Path(app_launcher.__file__).read_bytes(),
        man=(source / "docs/blackforge.1").read_bytes(),
        **{shell: script(shell).encode() for shell in ("bash", "zsh", "fish")},
    )


def _inventory(paths: AppPaths, contents: dict[str, bytes]) -> list[dict]:
    files = destinations(paths)
    return [
        {"kind": kind, "path": str(files[kind]), "digest": digest(content)}
        for kind, content in contents.items()
    ]


def _known_files(paths: AppPaths, receipts: list[dict]) -> dict[Path, set[str]]:
    files = destinations(paths)
    known = {path: set() for path in files.values()}
    for receipt in receipts:
        for record in receipt["integrations"]:
            target = files[record["kind"]]
            if str(target) != record["path"]:
                raise AppStateError(
                    f"Integration destination mismatch. Check XDG settings: {target}"
                )
            known[target].add(record["digest"])
    return known


def _write(file: Path, content: bytes, mode: int = 0o644) -> None:
    check_path(file)
    ensure_directory_durable(file.parent)
    owned(file.parent, directory=True)
    if file.exists() or file.is_symlink():
        owned(file)
    fd, name = tempfile.mkstemp(dir=file.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            temporary.chmod(mode)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, file)
        fsync_directory_durable(file.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _check_launcher(paths: AppPaths, marker: str | None) -> None:
    launcher = paths.launcher
    check_path(launcher)
    if not launcher.is_symlink():
        if launcher.exists() or marker == V1:
            raise AppStateError(f"Missing or unrelated launcher: {launcher}")
        return
    valid = [paths.root / "launcher.py"] if marker else []
    if marker == V1:
        valid.append(paths.root / "venv/bin/blackforge")
    if launcher.readlink() not in valid:
        raise AppStateError(f"Refusing unrelated launcher symlink: {launcher}")


def _link(paths: AppPaths) -> None:
    launcher = paths.launcher
    stable = paths.root / "launcher.py"
    if launcher.is_symlink() and launcher.readlink() == stable:
        return
    ensure_directory_durable(launcher.parent)
    owned(launcher.parent, directory=True)
    with tempfile.TemporaryDirectory(dir=launcher.parent) as temp:
        link = Path(temp) / "blackforge"
        link.symlink_to(stable)
        os.replace(link, launcher)
    fsync_directory_durable(launcher.parent)


def _preflight(
    paths: AppPaths,
    contents: dict[str, bytes],
    known: dict[Path, set[str]],
    *,
    legacy: bool = False,
) -> None:
    for kind, file in destinations(paths).items():
        check_path(file)
        if kind == "launcher":
            file = paths.root / "launcher.py"
        if not file.exists() and not file.is_symlink():
            continue
        owned(file)
        actual = digest(file.read_bytes())
        if actual in known[destinations(paths)[kind]]:
            continue
        if legacy and (actual == digest(contents[kind]) or (
            kind == "man" and actual ==
            "3fa54ef2e63d2b25f335a632811d65a79e850568daef76237f7173da2bc5ebe6"
        )):
            continue
        raise AppStateError(
            f"Unrelated or modified file; review or move before retrying: {file}"
        )


def _migrate(paths: AppPaths, contents: dict[str, bytes]) -> dict:
    root = paths.root
    python = interpreter_for(root, LEGACY)
    owned(python.with_name("blackforge"))
    pointer = root / "current.json"
    if pointer.exists() or pointer.is_symlink():
        receipt = inspect_selection(root)
    else:
        if paths.launcher.readlink() != python.with_name("blackforge"):
            raise AppStateError("Cannot prove ownership of the legacy launcher.")
        if receipt_path(root, LEGACY).exists():
            receipt = completed(root, LEGACY)
        else:
            version = distribution_version(python)
            # Adopt only byte-matching legacy integrations.
            existing = {
                kind: data if kind == "launcher" else destinations(paths)[kind].read_bytes()
                for kind, data in contents.items()
                if kind == "launcher" or destinations(paths)[kind].exists()
            }
            receipt = {
                "schema_version": 1,
                "selection": LEGACY,
                "version": version,
                "artifact_sha256": None,
                "verification": "legacy-observed",
                "predecessor": None,
                "integrations": _inventory(paths, existing),
            }
            write_receipt(root, receipt)
        select_completed(root, LEGACY)
    _known_files(paths, [receipt])
    _write(root / "launcher.py", contents["launcher"], 0o755)
    _link(paths)
    output = run_step(
        "legacy launcher verification", [str(paths.launcher), "--version"]
    )
    if output.split()[-1:] != [receipt["version"]]:
        raise AppStateError(
            "Legacy launcher version mismatch; no new generation selected."
        )
    _write(root / ".blackforge-install", (V2 + "\n").encode())
    return receipt


def install(paths: AppPaths, source: Path, wheel: Path) -> dict:
    version = wheel_version(wheel)
    contents = _contents(source)
    root = paths.root
    with app_lifecycle_lock(paths):
        marker = marker_version(root) if root.exists() or root.is_symlink() else None
        _check_launcher(paths, marker)
        pointer = root / "current.json"
        current = []
        if marker == V2 and (pointer.exists() or pointer.is_symlink()):
            current.append(inspect_selection(root))
            # Rollback selects code only. Integrations can belong to a newer
            # completed generation, or the previous one after interrupted setup.
            generations = root / "generations"
            if generations.exists():
                owned(generations, directory=True)
                for folder in generations.iterdir():
                    if (folder / "receipt.json").exists():
                        owned(folder, directory=True)
                        current.append(completed(root, selection_id(folder.name)))
            if (root / "legacy-receipt.json").exists():
                current.append(completed(root, LEGACY))
        known = _known_files(paths, current)
        if marker == V2 and not current:
            known[paths.launcher].add(digest(contents["launcher"]))
        _preflight(paths, contents, known, legacy=marker == V1)
        if marker is None:
            root.mkdir(mode=0o700)
            _write(root / ".blackforge-install", (V2 + "\n").encode())
            fsync_directory_durable(root.parent)
        if marker == V1:
            _migrate(paths, contents)
        elif not (root / "launcher.py").exists():
            _write(root / "launcher.py", contents["launcher"], 0o755)
        print(f"Staging BlackForge {version} at {root}")
        receipt = _install_generation_locked(
            paths,
            wheel,
            version=version,
            artifact_sha256=digest(wheel.read_bytes()),
            verification="local-wheel-sha256",
            integrations=_inventory(paths, contents),
        )
        try:
            if (root / "launcher.py").read_bytes() != contents["launcher"]:
                _write(root / "launcher.py", contents["launcher"], 0o755)
            _link(paths)
            for kind, path in destinations(paths).items():
                if kind != "launcher":
                    _write(path, contents[kind])
        except (AppStateError, OSError) as exc:
            raise AppStateError(
                f"App activated; integration incomplete. Inspect {exc} and rerun install.sh."
            ) from exc
        return receipt


def _removal_targets(paths: AppPaths) -> tuple[list[Path], list[dict]]:
    root = paths.root
    receipts = [inspect_selection(root)]
    targets = []
    allowed = {".blackforge-install", "launcher.py", "current.json", "generations"}
    if (root / "legacy-receipt.json").exists():
        receipts.append(completed(root, LEGACY))
        allowed.update({"legacy-receipt.json", "venv"})
        targets.append(root / "venv")
    for item in root.iterdir():
        if item.name not in allowed or item.is_symlink():
            raise AppStateError(f"Unexpected installation item, not removing: {item}")
    generations = root / "generations"
    if generations.exists():
        owned(generations, directory=True)
        for folder in generations.iterdir():
            if selection_id(folder.name) == LEGACY:
                raise AppStateError(f"Unexpected generation: {folder}")
            owned(folder, directory=True)
            if {p.name for p in folder.iterdir()} != {"venv", "receipt.json"}:
                raise AppStateError(
                    f"Incomplete or foreign candidate; review manually: {folder}"
                )
            receipts.append(completed(root, folder.name))
            targets.append(folder)
    for target in targets:
        if target.resolve(strict=True) != target or not target.is_relative_to(root):
            raise AppStateError(f"Unsafe uninstall target: {target}")
    return targets, receipts


def uninstall(paths: AppPaths, source: Path) -> None:
    root = paths.root
    with app_lifecycle_lock(paths):
        marker = marker_version(root)
        _check_launcher(paths, marker)
        if marker == V1:
            contents = _contents(source)
            _preflight(paths, contents, _known_files(paths, []), legacy=True)
            _migrate(paths, contents)
        targets, receipts = _removal_targets(paths)
        known = _known_files(paths, receipts)
        stable = root / "launcher.py"
        owned(stable)
        if digest(stable.read_bytes()) not in known[paths.launcher]:
            raise AppStateError(f"Refusing to remove a modified launcher: {stable}")
        for path, hashes in known.items():
            check_path(path)
            if path == paths.launcher or not (path.exists() or path.is_symlink()):
                continue
            if (
                path.is_symlink()
                or not path.is_file()
                or digest(path.read_bytes()) not in hashes
            ):
                print(f"Retained modified or unrelated integration: {path}")
                continue
            owned(path)
            path.unlink()
        if paths.launcher.is_symlink():
            paths.launcher.unlink()
        for target in targets:
            shutil.rmtree(target)
        if (root / "generations").exists():
            (root / "generations").rmdir()
        for name in (
            "launcher.py",
            "current.json",
            "legacy-receipt.json",
            ".blackforge-install",
        ):
            (root / name).unlink(missing_ok=True)
        root.rmdir()
    print(
        "BlackForge application files removed. Installed tools, workspaces and history left untouched."
    )
    print("Retained any shared package lock and /usr/lib/tmpfiles.d/blackforge.conf.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=["install", "uninstall"])
    parser.add_argument("source", type=Path)
    args = parser.parse_args(argv)
    try:
        paths = user_app_paths()
        if args.operation == "install":
            with tempfile.TemporaryDirectory(prefix="blackforge-build-") as directory:
                wheel = build_wheel(args.source, Path(directory))
                install(paths, args.source, wheel)
        else:
            uninstall(paths, args.source)
    except (OSError, AppStateError) as exc:
        print(f"BlackForge: {exc}", file=sys.stderr)
        return 1
    return 0

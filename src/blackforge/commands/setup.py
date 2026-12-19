from __future__ import annotations

import argparse
import platform
import shutil

from ..backend import PacmanBackend
from ..catalog import Catalog
from ..output import emit_json, table
from .common import _confirm
from .context import CommandContext, CommandSpec


def _doctor(
    backend: PacmanBackend,
    catalog: Catalog,
    as_json: bool,
    *,
    fix: bool = False,
    dry_run: bool = False,
    install_completions: bool = False,
) -> int:
    from ..doctor import apply_doctor_repairs, doctor_repair_plan

    checks: dict[str, object] = {
        "operating_system": platform.system(),
        "architecture": platform.machine(),
        "python": platform.python_version(),
        "pacman_found": shutil.which("pacman") is not None,
        "sudo_found": shutil.which("sudo") is not None,
        "blackarch_repo_enabled": backend.repo_enabled,
        "catalog_tools": len(catalog.tools),
        "catalog_fetched_at": catalog.fetched_at,
        "catalog_source": catalog.source,
    }
    actions = doctor_repair_plan(install_completions=install_completions)
    repairs = apply_doctor_repairs(actions, dry_run=dry_run) if fix else actions
    checks["repairs"] = [action.to_dict() for action in repairs]
    if as_json:
        emit_json(checks)
    else:
        table(
            ["Check", "Value"],
            ((key, value) for key, value in checks.items() if key != "repairs"),
        )
        if repairs:
            print("\nSafe user-local repairs:")
            table(
                ["Status", "Action", "Path", "Reason"],
                (
                    (action.status, action.kind, action.path, action.reason)
                    for action in repairs
                ),
            )
    if fix and any(action.status == "failed" for action in repairs):
        return 1
    return 0 if backend.supported and backend.repo_enabled else 2


def _repo_enable(args: argparse.Namespace, backend: PacmanBackend) -> int:
    if backend.repo_enabled:
        print("The [blackarch] repository is already configured.")
        return 0
    backend.require_supported()
    script, digest, sha1, checksum_matched = backend.download_strap(
        reviewed_sha256=args.strap_sha256
    )
    try:
        print(f"Downloaded official script: {script}")
        print(f"SHA-256: {digest}")
        checksum_state = (
            "matched" if checksum_matched else "MISMATCH - exact SHA-256 approved"
        )
        print(f"Official SHA-1 check: {sha1} ({checksum_state})")
        if not checksum_matched:
            print(
                "WARNING: The downloaded root setup script does not match the "
                "pinned BlackArch checksum."
            )
        preview = "\n".join(
            script.read_text(encoding="utf-8", errors="replace").splitlines()[:12]
        )
        print("\nFirst 12 lines:\n")
        print(preview)
        if args.dry_run:
            print("\nDry run: the script was not executed.")
            return 0
        if not args.yes and not _confirm(
            "Run this official BlackArch setup script as root?"
        ):
            print("Cancelled.")
            return 1
        return backend.enable_repo(script).returncode
    finally:
        try:
            script.unlink()
        except OSError:
            pass


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "setup_command",
        nargs="?",
        choices=("check", "repair", "repository", "completions"),
        help="readiness/setup scope (default: repository)",
    )
    parser.add_argument(
        "--strap-sha256",
        metavar="SHA256",
        help="approve one manually reviewed strap.sh by its exact SHA-256",
    )


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    backend = context.backend
    if args.setup_command in {"check", "repair", "completions"}:
        setup_catalog = context.catalog
        return _doctor(
            backend,
            setup_catalog,
            args.json,
            fix=args.setup_command in {"repair", "completions"},
            dry_run=args.dry_run,
            install_completions=args.setup_command == "completions",
        )
    return _repo_enable(args, backend)


SPEC = CommandSpec(
    "setup",
    "enable and initialize the official BlackArch repository",
    configure,
    handle,
)


def configure_doctor(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--fix",
        action="store_true",
        help="apply only the displayed user-local repairs",
    )
    parser.add_argument(
        "--install-completions",
        action="store_true",
        help="include user-local bash, zsh, and fish completion files",
    )


def handle_doctor(args: argparse.Namespace, context: CommandContext) -> int:
    catalog = context.catalog
    backend = context.package_backend
    return _doctor(
        backend,
        catalog,
        args.json,
        fix=args.fix,
        dry_run=args.dry_run,
        install_completions=args.install_completions,
    )


DOCTOR_SPEC = CommandSpec(
    "doctor",
    "check the host and repair safe user-local state",
    configure_doctor,
    handle_doctor,
)


def configure_repo(parser: argparse.ArgumentParser) -> None:
    repo_commands = parser.add_subparsers(dest="repo_command", required=True)
    repo_commands.add_parser("status", help="show whether [blackarch] is configured")
    repo_enable = repo_commands.add_parser(
        "enable",
        help="download, verify, inspect, and run the official strap.sh",
    )
    repo_enable.add_argument(
        "--strap-sha256",
        metavar="SHA256",
        help="approve one manually reviewed strap.sh by its exact SHA-256",
    )


def handle_repo(args: argparse.Namespace, context: CommandContext) -> int:
    backend = context.backend
    if args.repo_command == "status":
        value = {"enabled": backend.repo_enabled, "supported": backend.supported}
        emit_json(value) if args.json else print(
            "enabled" if value["enabled"] else "not enabled"
        )
        return 0 if value["enabled"] else 2
    return _repo_enable(args, backend)


REPO_SPEC = CommandSpec(
    "repo",
    "inspect or enable the official BlackArch repository",
    configure_repo,
    handle_repo,
)

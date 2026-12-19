from __future__ import annotations

import argparse
from pathlib import Path

from ..backend import PacmanBackend
from ..lockfiles import compare_lock, create_lock, read_lock, sbom_from_lock, write_lock
from ..output import emit_json, table
from ..storage import atomic_write_json
from .context import CommandContext, CommandSpec


def _handle_lock(args: argparse.Namespace, backend: PacmanBackend) -> int:
    if args.lock_command == "create":
        value = create_lock(backend, args.names)
        if not args.dry_run:
            write_lock(args.path, value)
        if args.json:
            emit_json({**value, "output": str(args.path), "saved": not args.dry_run})
        else:
            action = "Would write" if args.dry_run else "Wrote"
            print(f"{action} {len(value['packages'])} locked packages to {args.path}")
        return 0
    value = read_lock(args.path)
    if args.lock_command == "compare":
        backend.require_supported()
        result = compare_lock(value, backend.installed_packages())
        if args.json:
            emit_json(result)
        else:
            table(
                ["State", "Package", "Locked", "Installed"],
                (
                    (
                        state,
                        item["name"],
                        item["version"],
                        item.get("installed_version") or "-",
                    )
                    for state, key in (
                        ("missing", "missing"),
                        ("drift", "version_drift"),
                        ("matched", "matched"),
                    )
                    for item in result[key]
                ),
            )
        return 0 if result["matches"] else 2
    sbom = sbom_from_lock(value, args.format)
    if not args.dry_run:
        atomic_write_json(args.output, sbom)
    if args.json:
        emit_json(
            {
                "output": str(args.output),
                "format": args.format,
                "saved": not args.dry_run,
            }
        )
    else:
        print(
            ("Would write" if args.dry_run else "Wrote")
            + f" {args.format} SBOM to {args.output}"
        )
    return 0


def configure(parser: argparse.ArgumentParser) -> None:
    lock_commands = parser.add_subparsers(dest="lock_command", required=True)
    lock_create = lock_commands.add_parser(
        "create", help="record exact installed versions"
    )
    lock_create.add_argument("path", type=Path, help="destination lockfile")
    lock_create.add_argument(
        "names",
        nargs="*",
        help="security packages (default: all recognized installed tools)",
    )
    lock_compare = lock_commands.add_parser(
        "compare", help="compare this machine with a lockfile"
    )
    lock_compare.add_argument("path", type=Path, help="lockfile to compare")
    lock_sbom = lock_commands.add_parser(
        "sbom", help="export CycloneDX or SPDX JSON from a lockfile"
    )
    lock_sbom.add_argument("path", type=Path, help="source lockfile")
    lock_sbom.add_argument("output", type=Path, help="destination SBOM JSON")
    lock_sbom.add_argument(
        "--format", choices=("cyclonedx", "spdx"), default="cyclonedx"
    )


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    backend = context.backend
    return _handle_lock(args, backend)


SPEC = CommandSpec(
    "lock", "create version locks, compare drift, or export an SBOM", configure, handle
)

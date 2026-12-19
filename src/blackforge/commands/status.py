from __future__ import annotations

import argparse
from pathlib import Path

from ..catalog import CatalogError, resolve_names
from ..health import audit_repository_snapshot, audit_tools
from ..output import emit_json, table
from ..repository import (
    REPOSITORY_DB_URL,
    download_repository_database,
    read_repository_database,
)
from ..storage import atomic_write_json
from .context import CommandContext, CommandSpec


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "names",
        nargs="*",
        help="BlackArch package names to audit; alternatively use --all",
    )
    parser.add_argument("--all", action="store_true", help="audit every catalog entry")
    parser.add_argument(
        "--executables",
        action="store_true",
        help="for installed packages, verify declared /usr/bin files without executing them",
    )
    status_source = parser.add_mutually_exclusive_group()
    status_source.add_argument(
        "--remote",
        action="store_true",
        help="compare with the live official x86_64 repository database",
    )
    status_source.add_argument(
        "--repo-db",
        type=Path,
        help="compare with a downloaded blackarch.db file",
    )
    parser.add_argument("--output", type=Path, help="save the full JSON report")


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    catalog = context.catalog
    backend = context.package_backend
    if not args.names and not args.all:
        raise CatalogError("Provide package names or use --all")
    tools = catalog.tools if args.all else resolve_names(catalog, args.names)
    if args.remote or args.repo_db:
        if args.executables:
            raise CatalogError(
                "--executables requires local pacman, not --remote/--repo-db"
            )
        snapshot = (
            read_repository_database(args.repo_db)
            if args.repo_db
            else download_repository_database(REPOSITORY_DB_URL)
        )
        audit = audit_repository_snapshot(tools, snapshot)
    else:
        audit = audit_tools(tools, backend, check_executables=args.executables)
    payload = audit.to_dict()
    if args.output and not args.dry_run:
        atomic_write_json(args.output, payload)
    if args.json:
        emit_json(payload)
    else:
        table(
            ["Package", "Status", "Catalog", "Repository", "Installed", "Note"],
            (
                (
                    state.name,
                    state.status,
                    state.catalog_version,
                    state.repository_version or "-",
                    state.installed_version or "-",
                    state.note,
                )
                for state in audit.states
            ),
        )
        print(
            "\nSummary: "
            + ", ".join(f"{key}={value}" for key, value in audit.counts.items())
        )
    return audit.exit_code


SPEC = CommandSpec(
    "status", "check repository/install state", configure, handle, aliases=("check",)
)

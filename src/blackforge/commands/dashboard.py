from __future__ import annotations

import argparse
from pathlib import Path

from ..backend import BackendError
from ..dashboard import build_dashboard
from ..maintenance import load_bundled_maintenance
from ..output import emit_json
from .context import CommandContext, CommandSpec


def configure(parser: argparse.ArgumentParser) -> None:
    dashboard_commands = parser.add_subparsers(dest="dashboard_command", required=True)
    dashboard_build = dashboard_commands.add_parser(
        "build", help="write a script-free HTML report"
    )
    dashboard_build.add_argument("path", type=Path)
    dashboard_build.add_argument(
        "--record", action="store_true", help="append this observation to local history"
    )
    dashboard_build.add_argument(
        "--history", type=Path, help="alternate JSON history path"
    )


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    catalog = context.catalog
    backend = context.package_backend
    history = (
        args.history or Path.home() / ".local/state/blackforge/dashboard-history.json"
    )
    available_count = None
    if backend.supported and backend.repo_enabled:
        try:
            available_count = len(backend.available_packages())
        except BackendError:
            available_count = None
    value = build_dashboard(
        args.path,
        catalog,
        load_bundled_maintenance(),
        history_path=history,
        record=args.record and not args.dry_run,
        write=not args.dry_run,
        available_count=available_count,
    )
    if args.json:
        emit_json({**value, "saved": not args.dry_run})
    else:
        print(("Would build" if args.dry_run else "Built") + f" dashboard: {args.path}")
    return 0


SPEC = CommandSpec(
    "dashboard", "build a portable HTML maintenance dashboard", configure, handle
)

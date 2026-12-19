from __future__ import annotations

import argparse

from ..catalog import CATALOG_URL, bundled_catalog, download_catalog
from ..output import emit_json, table
from ..updates import compare_catalogs, read_report, save_report
from .context import CommandContext, CommandSpec


def _display_update_report(report, as_json: bool) -> None:
    if as_json:
        emit_json(report.to_dict())
        return
    table(
        ["Check", "Count"],
        (
            ("Previous catalog", report.old_count),
            ("Live catalog", report.new_count),
            ("Added", len(report.added)),
            ("Removed", len(report.removed)),
            ("Version changes", len(report.changed)),
        ),
    )
    if report.added:
        print("Added: " + ", ".join(report.added[:20]))
    if report.removed:
        print("Removed: " + ", ".join(report.removed[:20]))


def _handle_updates(args: argparse.Namespace) -> int:
    if args.updates_command == "check":
        live = download_catalog(args.url)
        report = compare_catalogs(bundled_catalog().tools, live.tools)
        if not args.dry_run:
            save_report(report)
    else:
        report = read_report()
    _display_update_report(report, args.json)
    return 0


def configure(parser: argparse.ArgumentParser) -> None:
    updates_commands = parser.add_subparsers(dest="updates_command", required=True)
    updates_check = updates_commands.add_parser(
        "check",
        help="compare the bundled catalog with the live official catalog",
    )
    updates_check.add_argument(
        "--url",
        default=CATALOG_URL,
        help="HTTPS catalog URL to compare",
    )
    updates_commands.add_parser("show", help="show the last saved change report")


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    return _handle_updates(args)


SPEC = CommandSpec(
    "updates", "check or show BlackArch catalog changes", configure, handle
)

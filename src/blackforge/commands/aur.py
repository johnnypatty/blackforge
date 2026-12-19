from __future__ import annotations

import argparse

from ..aur import AurError, aur_info, search_aur
from ..output import emit_json, table
from .common import _positive_int
from .context import CommandContext, CommandSpec


def _handle_aur(args: argparse.Namespace) -> int:
    if not args.enable_aur:
        raise AurError(
            "AUR discovery is opt-in. Re-run with `--enable-aur`; BlackForge will read metadata only."
        )
    if args.aur_command == "search":
        value = search_aur(" ".join(args.query), limit=args.limit)
        if args.json:
            emit_json(value)
        else:
            table(
                [
                    "Name",
                    "Version",
                    "Maintainer",
                    "Votes",
                    "Out of date",
                    "Description",
                ],
                (
                    (
                        item["name"],
                        item["version"],
                        item["maintainer"] or "orphan",
                        item["votes"],
                        item["out_of_date"] or "no",
                        item["description"],
                    )
                    for item in value
                ),
            )
        return 0 if value else 1
    value = aur_info(args.name)
    emit_json(value) if args.json else table(["Field", "Value"], value.items())
    return 0


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--enable-aur",
        action="store_true",
        help="acknowledge that AUR content is unsupported and user-submitted",
    )
    aur_commands = parser.add_subparsers(dest="aur_command", required=True)
    aur_search = aur_commands.add_parser(
        "search", help="search metadata; never download or execute PKGBUILDs"
    )
    aur_search.add_argument("query", nargs="+")
    aur_search.add_argument("--limit", type=_positive_int, default=25)
    aur_info_parser = aur_commands.add_parser(
        "info", help="show metadata for one exact AUR package"
    )
    aur_info_parser.add_argument("name")


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    return _handle_aur(args)


SPEC = CommandSpec(
    "aur", "opt in to read-only AUR metadata discovery", configure, handle
)

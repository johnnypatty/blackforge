"""The runtime command registry: parser, help, aliases and dispatch."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

from .. import __version__
from . import (
    audit,
    aur,
    collection,
    community,
    completion,
    dashboard,
    environment,
    export,
    help,
    history,
    install,
    integration,
    lock,
    maintenance,
    mirror,
    plan,
    portable,
    profile,
    remove,
    resume,
    search,
    setup,
    show,
    snapshot,
    status,
    tui,
    update,
    updates,
    upgrade,
    workspace,
)
from .context import CommandContext, CommandSpec
from .legacy import LegacyRoute


@dataclass
class CliUsageError(Exception):
    message: str
    usage: str

    def __str__(self) -> str:
        return self.message


class BlackForgeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise CliUsageError(message=message, usage=self.format_usage())


SPECS = (
    help.SPEC,
    help.VERSION_SPEC,
    setup.SPEC,
    update.SYNC_SPEC,
    search.LIST_SPEC,
    search.NAMES_SPEC,
    search.SPEC,
    show.SPEC,
    search.CATEGORIES_SPEC,
    setup.DOCTOR_SPEC,
    status.SPEC,
    install.SPEC,
    remove.SPEC,
    upgrade.SPEC,
    update.SPEC,
    setup.REPO_SPEC,
    profile.SPEC,
    export.SPEC,
    completion.SPEC,
    tui.INTERACTIVE_SPEC,
    tui.SPEC,
    plan.SPEC,
    history.SPEC,
    resume.SPEC,
    mirror.SPEC,
    updates.SPEC,
    update.SELF_UPDATE_SPEC,
    environment.SPEC,
    maintenance.SPEC,
    collection.SPEC,
    audit.SPEC,
    lock.SPEC,
    snapshot.SPEC,
    community.SPEC,
    aur.SPEC,
    dashboard.SPEC,
    integration.SPEC,
    workspace.SPEC,
)
ROUTES = {name: spec for spec in SPECS for name in (spec.name, *spec.aliases)}
PRIMARY_COMMAND_SPECS = (
    setup.SPEC,
    search.SPEC,
    show.SPEC,
    install.SPEC,
    remove.SPEC,
    update.SPEC,
    status.SPEC,
    workspace.SPEC,
    history.SPEC,
    tui.SPEC,
)
PRIMARY_ROUTE_ADAPTERS = {(spec.name,): spec for spec in PRIMARY_COMMAND_SPECS}
V05_COMPAT_ADAPTERS = {
    spec.name: spec for spec in SPECS if spec not in PRIMARY_COMMAND_SPECS
}
LEGACY_ROUTE_DESTINATIONS = {
    name: (spec.name,) if spec in PRIMARY_COMMAND_SPECS else ("compat", spec.name)
    for name, spec in ROUTES.items()
    if (name,) not in PRIMARY_ROUTE_ADAPTERS
}


def route_adapter(destination: tuple[str, ...]) -> CommandSpec:
    if destination in PRIMARY_ROUTE_ADAPTERS:
        return PRIMARY_ROUTE_ADAPTERS[destination]
    if (
        len(destination) == 2
        and destination[0] == "compat"
        and destination[1] in V05_COMPAT_ADAPTERS
    ):
        return V05_COMPAT_ADAPTERS[destination[1]]
    raise RuntimeError(f"Unregistered compatibility destination: {destination}")


LEGACY_ROUTES = tuple(
    LegacyRoute(name, destination, route_adapter(destination))
    for name, destination in LEGACY_ROUTE_DESTINATIONS.items()
)

ALL_MUTATING_ROUTES = tuple(
    sorted(
        {
            argv
            for spec in (*PRIMARY_COMMAND_SPECS, *LEGACY_ROUTES)
            for argv in spec.mutation_cases
            if argv and argv[0] != "setup"
        }
    )
)


class _BlackForgeRootParser(BlackForgeArgumentParser):
    def format_help(self) -> str:
        return (
            "usage: blackforge [GLOBAL OPTIONS] COMMAND ...\n\n"
            "Safely discover, review, install, and manage Arch security tools.\n\n"
            "commands:\n"
            "  setup      check readiness and perform separately confirmed setup\n"
            "  search     discover reviewed packages and metadata\n"
            "  show       inspect one source-qualified package\n"
            "  install    review and install signed packages\n"
            "  remove     review and remove installed packages\n"
            "  update     update packages, repositories, catalog, or BlackForge\n"
            "  status     inspect system, package, maintenance, or security state\n"
            "  workspace  create and apply reproducible tool workspaces\n"
            "  history    inspect transactions and recovery guidance\n"
            "  tui        open the guided full-screen Install Center\n\n"
            "global options:\n"
            "  -h, --help  show help   --version  show version   --json  JSON output\n"
            "  --dry-run   validate and preview without writes   -y, --yes  confirm\n"
            "  --catalog PATH  use a catalog file   --no-color  disable color\n\n"
            "  --read-only  reject changes   blackforge help --all  show every command\n"
        )


def build_parser() -> argparse.ArgumentParser:
    parser = _BlackForgeRootParser(
        prog="blackforge",
        description="Navigate and manage the official BlackArch tool repository.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Start here:\n"
            "  blackforge help install\n"
            '  blackforge search "network mapper"\n'
            "  blackforge --dry-run install amass\n"
            "  blackforge doctor\n\n"
            "Security tools must only be used on systems you own or are authorized to test."
        ),
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    parser.add_argument("--catalog", type=Path, help="use a specific catalog JSON file")
    parser.add_argument(
        "--json", action="store_true", help="emit machine-readable JSON"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="preview the command without changing packages or files",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="skip confirmation and pass --noconfirm to pacman",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="disable terminal color",
    )
    parser.add_argument(
        "--read-only",
        action="store_true",
        default=argparse.SUPPRESS,
        help="reject commands that could change state",
    )
    subparsers = parser.add_subparsers(
        dest="command",
        metavar="COMMAND",
        parser_class=BlackForgeArgumentParser,
    )
    for spec in SPECS:
        child = subparsers.add_parser(spec.name, aliases=spec.aliases, help=spec.help)
        spec.configure(child)
    portable.register(subparsers)
    return parser


build_primary_parser = build_parser


def dispatch(args: argparse.Namespace, context: CommandContext) -> int:
    if args.command in portable.COMMANDS:
        return portable.handle(args)
    return ROUTES[args.command].handler(args, context)

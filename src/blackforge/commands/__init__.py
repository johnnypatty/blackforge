"""Goal-oriented v0.6 command registry and handler boundaries."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn, Protocol

from .. import __version__
from ..backend import PacmanBackend
from ..catalog import Catalog
from ..sources import ArchToolCatalog
from ..transactions import TransactionJournal


@dataclass(frozen=True, slots=True)
class CliUsageError(Exception):
    message: str
    usage: str

    def __str__(self) -> str:
        return self.message


class BlackForgeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise CliUsageError(message=message, usage=self.format_usage())


class OutputWriter(Protocol):
    def success(self, payload: Mapping[str, object], human: str) -> None: ...

    def error(
        self,
        payload: Mapping[str, object],
        human: str,
        *,
        exit_code: int,
    ) -> None: ...


CommandDispatcher = Callable[[str, argparse.Namespace], int]


@dataclass(frozen=True, slots=True)
class CommandServices:
    backend: PacmanBackend
    catalog: Catalog
    arch_catalog: ArchToolCatalog
    journal: TransactionJournal
    output: OutputWriter
    dispatch: CommandDispatcher


@dataclass(frozen=True, slots=True)
class CommandSpec:
    name: str
    help: str
    configure: Callable[[argparse.ArgumentParser], None]
    handler: Callable[[argparse.Namespace, CommandServices], int]
    mutation_cases: tuple[tuple[str, ...], ...] = ()


@dataclass(frozen=True, slots=True)
class LegacyRoute:
    alias: str
    destination: tuple[str, ...]
    configure: Callable[[argparse.ArgumentParser], None]
    handler: Callable[[argparse.Namespace, CommandServices], int]
    mutation_cases: tuple[tuple[str, ...], ...] = ()


def _dispatch(name: str, args: argparse.Namespace, services: CommandServices) -> int:
    return services.dispatch(name, args)


from . import (
    history,
    install,
    legacy,
    remove,
    search,
    setup,
    show,
    status,
    tui,
    update,
    workspace,
)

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

PRIMARY_ROUTE_ADAPTERS = {
    ("setup",): setup.SPEC,
    ("search",): search.SPEC,
    ("show",): show.SPEC,
    ("install",): install.SPEC,
    ("remove",): remove.SPEC,
    ("update",): update.SPEC,
    ("status",): status.SPEC,
    ("workspace",): workspace.SPEC,
    ("history",): history.SPEC,
    ("tui",): tui.SPEC,
}

V05_COMPAT_ADAPTERS = legacy.COMPAT_SPECS

LEGACY_ROUTE_DESTINATIONS = {
    "help": ("compat", "help"),
    "version": ("compat", "version"),
    "sync": ("compat", "sync"),
    "update-catalog": ("compat", "sync"),
    "list": ("search",),
    "names": ("search",),
    "info": ("show",),
    "categories": ("compat", "categories"),
    "doctor": ("setup",),
    "check": ("compat", "check"),
    "get": ("install",),
    "add": ("install",),
    "rm": ("remove",),
    "uninstall": ("remove",),
    "upgrade": ("update",),
    "repo": ("setup",),
    "profile": ("compat", "profile"),
    "export": ("compat", "export"),
    "completion": ("compat", "completion"),
    "interactive": ("tui",),
    "plan": ("compat", "plan"),
    "resume": ("history",),
    "mirror": ("compat", "mirror"),
    "updates": ("compat", "updates"),
    "self-update": ("update",),
    "env": ("compat", "env"),
    "maintenance": ("status",),
    "collection": ("compat", "collection"),
    "audit": ("status",),
    "lock": ("compat", "lock"),
    "snapshot": ("compat", "snapshot"),
    "community": ("compat", "community"),
    "aur": ("compat", "aur"),
    "dashboard": ("compat", "dashboard"),
    "integration": ("compat", "integration"),
}


def route_adapter(destination: tuple[str, ...]) -> CommandSpec:
    if destination in PRIMARY_ROUTE_ADAPTERS:
        return PRIMARY_ROUTE_ADAPTERS[destination]
    if len(destination) == 2 and destination[0] == "compat":
        try:
            return V05_COMPAT_ADAPTERS[destination[1]]
        except KeyError as exc:
            raise RuntimeError(
                f"Unregistered compatibility destination: {destination}"
            ) from exc
    raise RuntimeError(f"Unregistered compatibility destination: {destination}")


def legacy_route(alias: str, destination: tuple[str, ...]) -> LegacyRoute:
    adapter = route_adapter(destination)
    return LegacyRoute(
        alias=alias,
        destination=destination,
        configure=adapter.configure,
        handler=adapter.handler,
        mutation_cases=tuple(
            (alias, *arguments[1:]) for arguments in adapter.mutation_cases
        ),
    )


LEGACY_ROUTES = tuple(
    legacy_route(alias, destination)
    for alias, destination in LEGACY_ROUTE_DESTINATIONS.items()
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


def register_legacy_aliases(subcommands: argparse._SubParsersAction) -> None:
    for route in LEGACY_ROUTES:
        child = subcommands.add_parser(route.alias, help=argparse.SUPPRESS)
        route.configure(child)
        child.set_defaults(command_handler=route.handler, compatibility=route)


def build_primary_parser() -> BlackForgeArgumentParser:
    parser = BlackForgeArgumentParser(
        prog="blackforge",
        description="Safely discover, review, and manage Arch security tools.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("-y", "--yes", action="store_true")
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--no-color", action="store_true")
    names = ",".join(spec.name for spec in PRIMARY_COMMAND_SPECS)
    subcommands = parser.add_subparsers(
        dest="command",
        required=True,
        metavar="{" + names + "}",
    )
    for spec in PRIMARY_COMMAND_SPECS:
        child = subcommands.add_parser(spec.name, help=spec.help)
        spec.configure(child)
        child.set_defaults(command_handler=spec.handler)
    register_legacy_aliases(subcommands)
    return parser


__all__ = [
    "ALL_MUTATING_ROUTES",
    "LEGACY_ROUTES",
    "LEGACY_ROUTE_DESTINATIONS",
    "PRIMARY_COMMAND_SPECS",
    "PRIMARY_ROUTE_ADAPTERS",
    "V05_COMPAT_ADAPTERS",
    "BlackForgeArgumentParser",
    "CliUsageError",
    "CommandServices",
    "CommandSpec",
    "LegacyRoute",
    "OutputWriter",
    "build_primary_parser",
    "legacy_route",
    "register_legacy_aliases",
    "route_adapter",
]

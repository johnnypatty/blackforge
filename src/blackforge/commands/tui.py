from __future__ import annotations

import argparse

from ..backend import PacmanBackend
from ..catalog import Catalog
from ..output import table
from ..tui import run_install_center
from .common import _display_tools
from .context import CommandContext, CommandSpec
from .install_center_support import _build_install_center_controller
from .setup import _doctor


def _interactive(
    catalog: Catalog, backend: PacmanBackend, args: argparse.Namespace
) -> int:
    while True:
        print(
            "\nBlackForge\n"
            f"Catalog: {len(catalog.tools)} tools / {len(catalog.categories)} categories\n"
            "1) Search tools\n"
            "2) Browse categories\n"
            "3) System doctor\n"
            "4) Repository status\n"
            "5) Quit"
        )
        choice = input("> ").strip()
        if choice == "1":
            query = input("Search: ").strip()
            _display_tools(catalog.search(query, limit=25), False)
        elif choice == "2":
            table(
                ["Category", "Tools"],
                ((name, len(tools)) for name, tools in catalog.categories.items()),
            )
            category = input("Category (blank to go back): ").strip()
            if category:
                _display_tools(catalog.categories.get(category, [])[:100], False)
        elif choice == "3":
            _doctor(backend, catalog, False)
        elif choice == "4":
            print("enabled" if backend.repo_enabled else "not enabled")
        elif choice in {"5", "q", "quit"}:
            return 0


def configure_interactive(parser: argparse.ArgumentParser) -> None:
    pass


def handle_interactive(args: argparse.Namespace, context: CommandContext) -> int:
    catalog = context.catalog
    backend = context.package_backend
    return _interactive(catalog, backend, args)


INTERACTIVE_SPEC = CommandSpec(
    "interactive",
    "open a guided terminal menu",
    configure_interactive,
    handle_interactive,
)


def configure(parser: argparse.ArgumentParser) -> None:
    parser.description = (
        "Browse, filter, inspect, and select tools in a full-screen Linux terminal.\n"
        "Keys: arrows/j/k move, / searches, space selects, i shows details,\n"
        "Enter continues with a safe install preview, and q quits."
    )
    parser.formatter_class = argparse.RawDescriptionHelpFormatter


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    catalog = context.catalog
    backend = context.package_backend
    controller = _build_install_center_controller(catalog, backend)
    state = run_install_center(controller)
    result = state.result
    if result is None or result.kind in {"workspace", "export", "setup"}:
        return 0
    if result.kind == "cancelled":
        return 1
    if result.operation is None:
        return 0
    if result.operation.status in {"completed", "preview"}:
        return 0
    if result.operation.status in {"drifted", "diverged", "needs-review"}:
        return 3
    return 1


SPEC = CommandSpec(
    "tui", "open the full-screen searchable terminal interface", configure, handle
)

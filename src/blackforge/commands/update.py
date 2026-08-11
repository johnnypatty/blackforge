from __future__ import annotations

import argparse

from . import CommandServices, CommandSpec, _dispatch


def configure(parser: argparse.ArgumentParser) -> None:
    scopes = parser.add_subparsers(dest="scope", required=True)
    packages = scopes.add_parser("packages")
    packages.add_argument("references", nargs="*")
    packages.add_argument("--snapshot-policy", choices=("off", "optional", "required"), default="off")
    scopes.add_parser("repositories")
    scopes.add_parser("catalog")
    app = scopes.add_parser("app")
    app.add_argument("--apply", action="store_true")


def handle(args: argparse.Namespace, services: CommandServices) -> int:
    return _dispatch("update", args, services)


SPEC = CommandSpec(
    "update",
    "update packages, repositories, catalog, or BlackForge",
    configure,
    handle,
    mutation_cases=(("update", "packages"), ("update", "repositories")),
)

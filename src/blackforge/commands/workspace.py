from __future__ import annotations

import argparse
from pathlib import Path

from . import CommandServices, CommandSpec, _dispatch


def configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True)
    create = actions.add_parser("create")
    create.add_argument("path", type=Path)
    create.add_argument("references", nargs="*")
    for action in ("show", "plan", "apply", "verify", "capture", "export", "migrate"):
        child = actions.add_parser(action)
        child.add_argument("path", type=Path)


def handle(args: argparse.Namespace, services: CommandServices) -> int:
    return _dispatch("workspace", args, services)


SPEC = CommandSpec(
    "workspace",
    "create and apply reproducible tool workspaces",
    configure,
    handle,
    mutation_cases=(("workspace", "apply", "lab"),),
)

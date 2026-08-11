from __future__ import annotations

import argparse

from . import CommandServices, CommandSpec, _dispatch


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("references", nargs="+")
    parser.add_argument("--purge", action="store_true")
    parser.add_argument("--snapshot-policy", choices=("off", "optional", "required"), default="off")


def handle(args: argparse.Namespace, services: CommandServices) -> int:
    return _dispatch("remove", args, services)


SPEC = CommandSpec(
    "remove",
    "review and remove installed packages",
    configure,
    handle,
    mutation_cases=(("remove", "arch:extra/nmap"),),
)

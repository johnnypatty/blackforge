from __future__ import annotations

import argparse

from . import CommandServices, CommandSpec, _dispatch


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("references", nargs="+")
    parser.add_argument("--stage-downloads", action="store_true")
    parser.add_argument("--snapshot-policy", choices=("off", "optional", "required"), default="off")


def handle(args: argparse.Namespace, services: CommandServices) -> int:
    return _dispatch("install", args, services)


SPEC = CommandSpec(
    "install",
    "review and install signed packages",
    configure,
    handle,
    mutation_cases=(("install", "arch:extra/nmap"),),
)

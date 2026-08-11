from __future__ import annotations

import argparse

from . import CommandServices, CommandSpec, _dispatch


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("scope", choices=("system", "packages", "maintenance", "security"))
    parser.add_argument("references", nargs="*")


def handle(args: argparse.Namespace, services: CommandServices) -> int:
    return _dispatch("status", args, services)


SPEC = CommandSpec("status", "inspect system and package health", configure, handle)

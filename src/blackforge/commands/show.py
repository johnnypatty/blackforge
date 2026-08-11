from __future__ import annotations

import argparse

from . import CommandServices, CommandSpec, _dispatch


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("reference")


def handle(args: argparse.Namespace, services: CommandServices) -> int:
    return _dispatch("show", args, services)


SPEC = CommandSpec("show", "inspect one source-qualified package", configure, handle)

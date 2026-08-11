from __future__ import annotations

import argparse

from . import CommandServices, CommandSpec, _dispatch


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "scope",
        nargs="?",
        choices=("check", "repair", "repository", "completions"),
        default="check",
    )


def handle(args: argparse.Namespace, services: CommandServices) -> int:
    return _dispatch("setup", args, services)


SPEC = CommandSpec("setup", "check readiness and perform explicit setup", configure, handle)

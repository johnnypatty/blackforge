from __future__ import annotations

import argparse

from . import CommandServices, CommandSpec, _dispatch


def configure(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("list")
    for action in ("show", "reconcile", "recovery"):
        child = actions.add_parser(action)
        child.add_argument("transaction_id")


def handle(args: argparse.Namespace, services: CommandServices) -> int:
    return _dispatch("history", args, services)


SPEC = CommandSpec("history", "inspect transactions and recovery guidance", configure, handle)

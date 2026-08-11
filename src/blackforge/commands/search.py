from __future__ import annotations

import argparse

from . import CommandServices, CommandSpec, _dispatch


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("query", nargs="*")
    parser.add_argument("--source", choices=("all", "blackarch", "official-arch", "aur-metadata"), default="all")
    parser.add_argument("--category")
    parser.add_argument("--installed", choices=("all", "yes", "no", "unknown"), default="all")
    parser.add_argument("--available", choices=("all", "yes", "no", "unknown"), default="all")
    parser.add_argument("--maintenance", choices=("all", "current", "stale", "archived", "unknown"), default="all")


def handle(args: argparse.Namespace, services: CommandServices) -> int:
    return _dispatch("search", args, services)


SPEC = CommandSpec("search", "discover reviewed packages and metadata", configure, handle)

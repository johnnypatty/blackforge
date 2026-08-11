"""Lossless compatibility adapter metadata for the v0.5 command surface."""

from __future__ import annotations

import argparse

from . import CommandServices, CommandSpec, _dispatch


def _configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("arguments", nargs=argparse.REMAINDER)


def _handler(name: str):
    def handle(args: argparse.Namespace, services: CommandServices) -> int:
        return _dispatch(f"compat:{name}", args, services)

    return handle


COMPAT_NAMES = (
    "help",
    "version",
    "sync",
    "categories",
    "check",
    "profile",
    "export",
    "completion",
    "plan",
    "mirror",
    "updates",
    "env",
    "collection",
    "lock",
    "snapshot",
    "community",
    "aur",
    "dashboard",
    "integration",
)

COMPAT_SPECS = {
    name: CommandSpec(name, argparse.SUPPRESS, _configure, _handler(name))
    for name in COMPAT_NAMES
}

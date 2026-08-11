from __future__ import annotations

import argparse

from . import CommandServices, CommandSpec, _dispatch


def configure(_parser: argparse.ArgumentParser) -> None:
    return None


def handle(args: argparse.Namespace, services: CommandServices) -> int:
    return _dispatch("tui", args, services)


SPEC = CommandSpec("tui", "open the guided full-screen Install Center", configure, handle)

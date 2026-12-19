from __future__ import annotations

import argparse

from .context import CommandContext, CommandSpec


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("shell", choices=("bash", "zsh", "fish"))


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    from ..completion import script as completion_script

    print(completion_script(args.shell), end="")
    return 0


SPEC = CommandSpec(
    "completion", "print a bash, zsh, or fish completion script", configure, handle
)

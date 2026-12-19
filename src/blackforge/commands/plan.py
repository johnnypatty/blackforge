from __future__ import annotations

import argparse

from ..backend import PacmanBackend
from ..planner import plan_install, plan_remove, plan_upgrade
from .context import CommandContext, CommandSpec
from .package_support import _display_plan


def _handle_plan(args: argparse.Namespace, backend: PacmanBackend) -> int:
    planning_backend = backend if backend.supported else None
    if args.plan_command == "install":
        value = plan_install(args.names, backend=planning_backend, assume_yes=args.yes)
    elif args.plan_command == "remove":
        value = plan_remove(
            args.names,
            backend=planning_backend,
            assume_yes=args.yes,
            purge=args.purge,
        )
    else:
        value = plan_upgrade(args.names, backend=planning_backend, assume_yes=args.yes)
    _display_plan(value, args.json)
    return 0


def configure(parser: argparse.ArgumentParser) -> None:
    plan_commands = parser.add_subparsers(dest="plan_command", required=True)
    for action in ("install", "remove", "upgrade"):
        action_parser = plan_commands.add_parser(
            action,
            help=f"preview a package {action} without changing the system",
        )
        action_parser.add_argument(
            "names",
            nargs="*" if action == "upgrade" else "+",
            help=(
                "package names or source-qualified references; omit them only "
                "for a full-system upgrade plan"
            ),
        )
        if action == "remove":
            action_parser.add_argument(
                "--purge",
                action="store_true",
                help="preview pacman -Rns instead of conservative -R",
            )


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    backend = context.backend
    return _handle_plan(args, backend)


SPEC = CommandSpec(
    "plan",
    "preview dependencies, sizes, conflicts, and the exact pacman operation",
    configure,
    handle,
)

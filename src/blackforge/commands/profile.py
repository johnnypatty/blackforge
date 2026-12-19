from __future__ import annotations

import argparse
from pathlib import Path

from ..output import emit_json, table
from ..profile import read_profile, write_profile
from .context import CommandContext, CommandSpec
from .install import _run_install
from .package_support import _resolve_package_targets


def configure(parser: argparse.ArgumentParser) -> None:
    profile_commands = parser.add_subparsers(dest="profile_command", required=True)
    profile_create = profile_commands.add_parser(
        "create",
        help="validate and save a reusable package list",
    )
    profile_create.add_argument("path", type=Path, help="destination JSON file")
    profile_create.add_argument(
        "packages",
        nargs="+",
        help="BlackArch or curated official Arch package references",
    )
    profile_create.add_argument("--name", help="friendly profile name")
    profile_show = profile_commands.add_parser(
        "show",
        help="validate and display a saved profile",
    )
    profile_show.add_argument("path", type=Path, help="profile JSON file")
    profile_apply = profile_commands.add_parser(
        "apply",
        help="plan, confirm, and install a saved profile",
    )
    profile_apply.add_argument("path", type=Path, help="profile JSON file")


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    catalog = context.catalog
    backend = context.package_backend
    if args.profile_command == "create":
        targets = _resolve_package_targets(catalog, args.packages)
        if not args.dry_run:
            write_profile(args.path, args.name or args.path.stem, targets)
        print(
            f"Would save {len(targets)} packages to {args.path}"
            if args.dry_run
            else f"Saved {len(targets)} packages to {args.path}"
        )
        return 0
    name, packages = read_profile(args.path)
    targets = _resolve_package_targets(catalog, packages)
    if args.profile_command == "show":
        payload = {"name": name, "packages": targets}
        if args.json:
            emit_json(payload)
        else:
            table(
                ["Profile", "Package target"],
                ((name, target) for target in targets),
            )
        return 0
    install_args = argparse.Namespace(**vars(args))
    install_args.names = []
    install_args.category = None
    install_args.profile = args.path
    install_args.setup_repo = False
    return _run_install(install_args, catalog, backend)


SPEC = CommandSpec(
    "profile", "create or apply reproducible package profiles", configure, handle
)

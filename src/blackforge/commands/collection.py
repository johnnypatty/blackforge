from __future__ import annotations

import argparse

from ..backend import BackendError, PacmanBackend
from ..output import emit_json, table
from ..planner import plan_install
from ..presets import list_presets, resolve_preset, resolve_preset_packages
from .common import _confirm
from .context import CommandContext, CommandSpec
from .package_support import (
    _display_plan,
    _recorded_package_operation,
    _requires_blackarch,
)


def _handle_collection(
    args: argparse.Namespace,
    backend: PacmanBackend,
) -> int:
    if args.collection_command == "list":
        presets = list_presets()
        if args.json:
            emit_json([preset.to_dict() for preset in presets])
        else:
            table(
                ["ID", "Name", "Packages", "Description"],
                (
                    (
                        preset.id,
                        preset.name,
                        len(preset.packages),
                        preset.description,
                    )
                    for preset in presets
                ),
            )
        return 0
    preset = resolve_preset(args.name)
    packages = resolve_preset_packages(preset)
    if args.collection_command == "show":
        payload = {
            **preset.to_dict(),
            "resolved_packages": [package.to_dict() for package in packages],
        }
        if args.json:
            emit_json(payload)
        else:
            table(
                ["Source", "Repository", "Package", "Pacman target"],
                (
                    (
                        package.source,
                        package.repository,
                        package.name,
                        package.package_target,
                    )
                    for package in packages
                ),
            )
        return 0
    targets = [package.package_target for package in packages]
    planning_backend = backend if backend.supported else None
    value = plan_install(targets, backend=planning_backend, assume_yes=args.yes)
    _display_plan(value, args.json and (not args.apply or args.dry_run))
    if not args.apply or args.dry_run:
        return 0
    backend.require_supported()
    if _requires_blackarch(targets) and not backend.repo_enabled:
        raise BackendError("Enable BlackArch first with `blackforge setup`")
    if not args.yes and not _confirm(f"Install collection {preset.name}?"):
        print("Cancelled.")
        return 1
    return _recorded_package_operation(
        backend,
        "install",
        targets,
        lambda: backend.install(targets),
        snapshot_policy="required" if getattr(args, "snapshot", False) else "off",
    )


def configure(parser: argparse.ArgumentParser) -> None:
    collection_commands = parser.add_subparsers(
        dest="collection_command",
        required=True,
    )
    collection_commands.add_parser("list", help="list built-in collections")
    collection_show = collection_commands.add_parser("show", help="show one collection")
    collection_show.add_argument("name", help="built-in collection ID")
    collection_apply = collection_commands.add_parser(
        "apply",
        help="plan or install one built-in collection",
    )
    collection_apply.add_argument("name", help="built-in collection ID")
    collection_apply.add_argument(
        "--apply",
        action="store_true",
        help="install after review; plan-only by default",
    )
    collection_apply.add_argument(
        "--snapshot",
        action="store_true",
        help="create a Snapper snapshot immediately before installation",
    )


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    backend = context.backend
    return _handle_collection(args, backend)


SPEC = CommandSpec(
    "collection",
    "browse and apply reviewed security-tool collections",
    configure,
    handle,
)

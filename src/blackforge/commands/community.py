from __future__ import annotations

import argparse
from pathlib import Path

from ..backend import BackendError, PacmanBackend
from ..community import (
    bundled_community_presets,
    compare_community_presets,
    read_community_preset,
    resolve_community_operand,
    resolve_community_preset,
)
from ..output import emit_json, table
from ..planner import plan_install
from .common import _confirm
from .context import CommandContext, CommandSpec
from .package_support import (
    _display_plan,
    _recorded_package_operation,
    _requires_blackarch,
)


def _handle_community(args: argparse.Namespace, backend: PacmanBackend) -> int:
    if args.community_command == "list":
        presets = bundled_community_presets()
        if args.json:
            emit_json([preset.to_dict() for preset in presets])
        else:
            table(
                ["ID", "Name", "Packages", "Authors", "Tags"],
                (
                    (
                        preset.id,
                        preset.name,
                        len(preset.packages),
                        ", ".join(preset.authors),
                        ", ".join(preset.tags),
                    )
                    for preset in presets
                ),
            )
        return 0
    if args.community_command == "validate":
        preset = read_community_preset(args.path)
        payload = {
            **preset.to_dict(),
            "resolved_packages": [
                item.to_dict() for item in preset.resolved_packages()
            ],
        }
        if args.json:
            emit_json(payload)
        else:
            print(
                f"Valid data-only preset: {preset.id} ({len(preset.packages)} packages)"
            )
        return 0
    if args.community_command == "compare":
        comparison = compare_community_presets(
            resolve_community_operand(args.left),
            resolve_community_operand(args.right),
        )
        if args.json:
            emit_json(comparison)
        else:
            left = comparison["left"]
            right = comparison["right"]
            print(f"{left['id']} {left['version']} vs {right['id']} {right['version']}")
            table(
                ["Group", "Package"],
                (
                    (group.replace("_", " "), package)
                    for group in ("only_left", "shared", "only_right")
                    for package in comparison[group]
                ),
            )
        return 0
    preset = resolve_community_preset(args.name)
    packages = preset.resolved_packages()
    payload = {
        **preset.to_dict(),
        "resolved_packages": [item.to_dict() for item in packages],
    }
    if args.community_command == "show":
        if args.json:
            emit_json(payload)
        else:
            print(f"{preset.name}\n{preset.description}\n")
            table(
                ["Source", "Repository", "Package"],
                ((item.source, item.repository, item.name) for item in packages),
            )
        return 0
    targets = [item.package_target for item in packages]
    plan = plan_install(
        targets, backend=backend if backend.supported else None, assume_yes=args.yes
    )
    _display_plan(plan, args.json and (not args.apply or args.dry_run))
    if not args.apply or args.dry_run:
        return 0
    backend.require_supported()
    if _requires_blackarch(targets) and not backend.repo_enabled:
        raise BackendError("Enable BlackArch first with `blackforge setup`")
    if not args.yes and not _confirm(
        f"Install reviewed community preset {preset.name}?"
    ):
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
    community_commands = parser.add_subparsers(dest="community_command", required=True)
    community_commands.add_parser(
        "list", help="list release-reviewed community presets"
    )
    community_show = community_commands.add_parser(
        "show", help="show one reviewed preset"
    )
    community_show.add_argument("name")
    community_validate = community_commands.add_parser(
        "validate", help="validate a local preset without installing it"
    )
    community_validate.add_argument("path", type=Path)
    community_compare = community_commands.add_parser(
        "compare", help="compare two bundled IDs or local preset files"
    )
    community_compare.add_argument("left")
    community_compare.add_argument("right")
    community_apply = community_commands.add_parser(
        "apply", help="plan or install a reviewed preset"
    )
    community_apply.add_argument("name")
    community_apply.add_argument(
        "--apply",
        action="store_true",
        help="install after review; plan-only by default",
    )
    community_apply.add_argument(
        "--snapshot",
        action="store_true",
        help="create a Snapper snapshot before installation",
    )


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    backend = context.backend
    return _handle_community(args, backend)


SPEC = CommandSpec(
    "community",
    "browse, validate, and apply reviewed data-only community presets",
    configure,
    handle,
)

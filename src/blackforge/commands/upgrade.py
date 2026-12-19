from __future__ import annotations

import argparse

from ..operations import OperationOptions
from ..planner import plan_upgrade
from .common import _confirm
from .context import CommandContext, CommandSpec
from .package_support import (
    _display_plan,
    _execute_primary_plan,
    _recorded_package_operation,
    _resolve_package_targets,
    _supports_plan_v2,
    _v2_reference,
)


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "names",
        nargs="*",
        help="optional package names; omit them for a full Arch system upgrade",
    )
    parser.add_argument(
        "--snapshot",
        action="store_true",
        help="create a Snapper snapshot immediately before upgrading",
    )


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    catalog = context.catalog
    backend = context.package_backend
    targets = _resolve_package_targets(catalog, args.names) if args.names else []
    if _supports_plan_v2(backend) and backend.supported:
        return _execute_primary_plan(
            "upgrade",
            [_v2_reference(target) for target in targets],
            backend,
            OperationOptions(
                dry_run=args.dry_run,
                assume_yes=args.yes,
                snapshot_policy=(
                    "required" if getattr(args, "snapshot", False) else "off"
                ),
            ),
            as_json=args.json,
        )
    plan = plan_upgrade(
        targets,
        backend=backend if backend.supported else None,
        assume_yes=args.yes,
    )
    if args.dry_run:
        _display_plan(plan, args.json)
        return 0
    backend.require_supported()
    _display_plan(plan, False)
    if not args.yes and not _confirm(
        "Upgrade selected packages?" if args.names else "Run a full system upgrade?"
    ):
        print("Cancelled.")
        return 1
    if not targets:
        return _recorded_package_operation(
            backend,
            "upgrade",
            (),
            lambda: backend.upgrade(),
            snapshot_policy=("required" if getattr(args, "snapshot", False) else "off"),
        )
    return _recorded_package_operation(
        backend,
        "upgrade",
        targets,
        lambda: backend.upgrade(targets),
        snapshot_policy=("required" if getattr(args, "snapshot", False) else "off"),
    )


SPEC = CommandSpec(
    "upgrade", "upgrade the system or selected packages", configure, handle
)

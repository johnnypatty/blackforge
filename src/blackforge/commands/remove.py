from __future__ import annotations

import argparse

from ..backend import BackendError
from ..operations import OperationOptions
from ..planner import plan_remove
from .common import _confirm
from .context import CommandContext, CommandSpec
from .package_support import (
    _display_plan,
    _execute_primary_plan,
    _recorded_package_operation,
    _resolve_removal_names,
    _supports_plan_v2,
    _v2_reference,
)


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "names",
        nargs="+",
        help="installed package names or source-qualified references",
    )
    parser.add_argument(
        "--purge",
        action="store_true",
        help="also remove now-unused dependencies and config backups (-Rns)",
    )
    parser.add_argument(
        "--snapshot-policy",
        choices=("off", "optional", "required"),
        default="off",
        help="bind an explicit snapshot policy into the reviewed plan",
    )


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    catalog = context.catalog
    backend = context.package_backend
    names = _resolve_removal_names(catalog, args.names)
    if _supports_plan_v2(backend) and backend.supported:
        if not args.dry_run:
            installed = backend.installed_packages()
            missing = [name for name in names if name not in installed]
            if missing:
                raise BackendError("Package is not installed: " + ", ".join(missing))
        return _execute_primary_plan(
            "remove",
            [_v2_reference(reference) for reference in args.names],
            backend,
            OperationOptions(
                dry_run=args.dry_run,
                assume_yes=args.yes,
                snapshot_policy=getattr(args, "snapshot_policy", "off"),
                purge=args.purge,
            ),
            as_json=args.json,
        )
    plan = plan_remove(
        names,
        backend=backend if backend.supported else None,
        assume_yes=args.yes,
        purge=args.purge,
    )
    if args.dry_run:
        _display_plan(plan, args.json)
        return 0
    backend.require_supported()
    installed = backend.installed_packages()
    missing = [name for name in names if name not in installed]
    if missing:
        raise BackendError("Package is not installed: " + ", ".join(missing))
    _display_plan(plan, False)
    if not args.yes and not _confirm(f"Remove {len(names)} package(s)?"):
        print("Cancelled.")
        return 1
    return _recorded_package_operation(
        backend,
        "remove",
        args.names,
        lambda: backend.remove(names, purge=args.purge),
        purge=args.purge,
        snapshot_policy=getattr(args, "snapshot_policy", "off"),
    )


SPEC = CommandSpec(
    "remove",
    "remove installed packages",
    configure,
    handle,
    aliases=(
        "rm",
        "uninstall",
    ),
    mutation_cases=(("remove", "arch:extra/nmap"),),
)

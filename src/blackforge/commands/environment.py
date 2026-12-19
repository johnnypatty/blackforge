from __future__ import annotations

import argparse
from pathlib import Path

from ..backend import PacmanBackend
from ..catalog import Catalog
from ..environment import (
    EnvironmentFileError,
    create_environment,
    export_environment,
    plan_environment_import,
    read_environment,
)
from ..output import emit_json, table
from ..planner import plan_install
from ..sources import bundled_arch_catalog
from .common import _confirm
from .context import CommandContext, CommandSpec
from .package_support import _display_plan, _recorded_package_operation, _ref_target


def _environment_current(
    catalog: Catalog,
    backend: PacmanBackend,
) -> dict[str, str]:
    installed = backend.installed_packages()
    values = {
        f"blackarch:{name}": version
        for name, version in installed.items()
        if name in catalog.by_name
    }
    values.update(
        {
            f"arch:{name}": installed[name]
            for name in bundled_arch_catalog().by_name
            if name in installed
        }
    )
    return values


def _handle_environment(
    args: argparse.Namespace,
    catalog: Catalog,
    backend: PacmanBackend,
) -> int:
    if args.environment_command == "export":
        backend.require_supported()
        current = _environment_current(catalog, backend)
        manifest = create_environment(
            args.path.stem or "blackforge-environment",
            current,
        )
        if not args.dry_run:
            manifest = export_environment(
                args.path,
                manifest.name,
                manifest.packages,
                created_at=manifest.created_at,
            )
        emit_json(manifest.to_dict()) if args.json else print(
            f"Would export {len(manifest.packages)} packages to {args.path}"
            if args.dry_run
            else f"Exported {len(manifest.packages)} packages to {args.path}"
        )
        return 0
    manifest = read_environment(args.path)
    for package in manifest.packages:
        _ref_target(package.ref, catalog)
    current = _environment_current(catalog, backend) if backend.supported else {}
    import_plan = plan_environment_import(manifest, current)
    if args.json and (not args.apply or args.dry_run):
        emit_json(import_plan.to_dict())
    elif not args.apply or args.dry_run:
        table(
            ["State", "Count"],
            (
                ("Install", len(import_plan.install)),
                ("Already satisfied", len(import_plan.satisfied)),
                ("Version drift", len(import_plan.version_drift)),
                ("Ignored extras", len(import_plan.ignored_extras)),
            ),
        )
        print(import_plan.note)
    if not args.apply or args.dry_run:
        return 0
    backend.require_supported()
    if (import_plan.install or import_plan.version_drift) and not args.allow_newer:
        raise EnvironmentFileError(
            "The environment requires package installation or has version drift. "
            "Exact rolling-release versions cannot be promised; review the plan "
            "and rerun with --allow-newer to install current signed versions."
        )
    packages = [item.ref for item in import_plan.install]
    if args.allow_newer:
        packages.extend(item.ref for item in import_plan.version_drift)
    targets = [_ref_target(ref, catalog) for ref in packages]
    if not targets:
        print("Environment is already satisfied.")
        return 0
    value = plan_install(targets, backend=backend, assume_yes=args.yes)
    _display_plan(value, False)
    if not args.yes and not _confirm(
        f"Install {len(targets)} package(s) from this environment?"
    ):
        print("Cancelled.")
        return 1
    return _recorded_package_operation(
        backend,
        "environment-import",
        targets,
        lambda: backend.install(targets),
    )


def configure(parser: argparse.ArgumentParser) -> None:
    environment_commands = parser.add_subparsers(
        dest="environment_command",
        required=True,
    )
    environment_export = environment_commands.add_parser(
        "export",
        help="record explicitly installed security packages",
    )
    environment_export.add_argument("path", type=Path, help="destination JSON manifest")
    environment_import = environment_commands.add_parser(
        "import",
        help="validate and plan an exported environment",
    )
    environment_import.add_argument("path", type=Path, help="environment JSON manifest")
    environment_import.add_argument(
        "--apply",
        action="store_true",
        help="apply the reviewed plan; import is plan-only by default",
    )
    environment_import.add_argument(
        "--allow-newer",
        action="store_true",
        help="accept current signed rolling-repository versions",
    )


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    catalog = context.catalog
    backend = context.package_backend
    return _handle_environment(args, catalog, backend)


SPEC = CommandSpec(
    "env",
    "export or safely reproduce an Arch security-tool environment",
    configure,
    handle,
)

from __future__ import annotations

import argparse
from pathlib import Path

from .. import __version__
from ..backend import PacmanBackend
from ..catalog import CATALOG_URL, Catalog, default_cache_path, download_catalog
from ..catalog_updates import refresh_catalog
from ..operations import OperationOptions
from ..output import emit_json, table
from ..self_update import apply_release, check_latest
from .common import _confirm
from .context import CommandContext, CommandSpec
from .package_support import (
    _execute_primary_plan,
    _resolve_package_targets,
    _v2_reference,
)


def _catalog_refresh_has_changes(payload: dict[str, object]) -> bool:
    reconciliation = payload["reconciliation"]
    assert isinstance(reconciliation, dict)
    counts = reconciliation["counts"]
    assert isinstance(counts, dict)
    return any(int(counts[name]) for name in ("added", "removed", "changed"))


def _display_catalog_refresh(payload: dict[str, object], as_json: bool) -> None:
    if as_json:
        emit_json(payload)
        return
    table(
        ["Field", "Value"],
        (
            (name, payload[name])
            for name in ("operation", "path", "tools", "source", "saved")
            if name in payload
        ),
    )
    reconciliation = payload["reconciliation"]
    assert isinstance(reconciliation, dict)
    counts = reconciliation["counts"]
    assert isinstance(counts, dict)
    print(
        "Changes: "
        f"added={counts['added']}, removed={counts['removed']}, changed={counts['changed']}"
    )
    for section in ("added", "removed"):
        values = reconciliation[section]
        assert isinstance(values, list)
        for tool in values:
            assert isinstance(tool, dict)
            print(f"{section[:-1].capitalize()}: {tool['name']}")
    changed = reconciliation["changed"]
    assert isinstance(changed, list)
    for change in changed:
        assert isinstance(change, dict)
        fields = change["fields"]
        assert isinstance(fields, dict)
        for field, value in fields.items():
            assert isinstance(value, dict)
            print(
                f"Changed: {change['name']} {field}: "
                f"{value['before']} -> {value['after']}"
            )


def _run_catalog_refresh(
    args: argparse.Namespace,
    fallback_catalog: Catalog,
    *,
    operation: str | None = None,
) -> int:
    destination = args.output or default_cache_path()
    previous = Catalog.read(destination) if destination.exists() else fallback_catalog
    candidate = download_catalog(args.url)
    read_only = args.dry_run or args.diff or args.check
    payload = refresh_catalog(
        previous,
        candidate,
        destination,
        dry_run=read_only,
        approval_reason=args.approve_removals,
    )
    if operation is not None:
        payload = {"operation": operation, **payload}
    _display_catalog_refresh(payload, args.json)
    return 1 if args.check and _catalog_refresh_has_changes(payload) else 0


def _run_primary_update(
    args: argparse.Namespace,
    catalog: Catalog,
    backend: PacmanBackend,
) -> int:
    if args.update_command == "catalog":
        return _run_catalog_refresh(args, catalog, operation="catalog-update")
    backend.require_supported()
    if args.update_command == "repositories":
        return _execute_primary_plan(
            "refresh",
            (),
            backend,
            OperationOptions(dry_run=args.dry_run, assume_yes=args.yes),
            as_json=args.json,
        )
    targets = _resolve_package_targets(catalog, args.names) if args.names else []
    references = [_v2_reference(target) for target in targets]
    return _execute_primary_plan(
        "upgrade",
        references,
        backend,
        OperationOptions(
            dry_run=args.dry_run,
            assume_yes=args.yes,
            snapshot_policy=args.snapshot_policy,
        ),
        as_json=args.json,
    )


def configure_sync(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--url", default=CATALOG_URL, help="HTTPS catalog URL")
    parser.add_argument(
        "--output",
        type=Path,
        help="write to this path instead of the user cache",
    )
    sync_mode = parser.add_mutually_exclusive_group()
    sync_mode.add_argument(
        "--diff", action="store_true", help="show catalog changes without writing"
    )
    sync_mode.add_argument(
        "--check", action="store_true", help="exit 1 when catalog metadata changed"
    )
    parser.add_argument(
        "--approve-removals",
        metavar="REASON",
        help="record why an exceptional catalog shrink was reviewed",
    )


def handle_sync(args: argparse.Namespace, context: CommandContext) -> int:
    return _run_catalog_refresh(args, context.catalog)


SYNC_SPEC = CommandSpec(
    "sync",
    "refresh the catalog from blackarch.org",
    configure_sync,
    handle_sync,
    aliases=("update-catalog",),
)


def configure(parser: argparse.ArgumentParser) -> None:
    update_commands = parser.add_subparsers(dest="update_command", required=True)
    update_packages = update_commands.add_parser(
        "packages", help="upgrade packages using already synchronized databases"
    )
    update_packages.add_argument("names", nargs="*")
    update_packages.add_argument(
        "--snapshot-policy",
        choices=("off", "optional", "required"),
        default="off",
    )
    update_commands.add_parser(
        "repositories",
        help="separately confirm and record a pacman database refresh",
    )
    update_catalog = update_commands.add_parser(
        "catalog", help="refresh BlackForge website/tool metadata only"
    )
    update_catalog.add_argument("--url", default=CATALOG_URL)
    update_catalog.add_argument("--output", type=Path)
    update_catalog_mode = update_catalog.add_mutually_exclusive_group()
    update_catalog_mode.add_argument(
        "--diff", action="store_true", help="show catalog changes without writing"
    )
    update_catalog_mode.add_argument(
        "--check", action="store_true", help="exit 1 when catalog metadata changed"
    )
    update_catalog.add_argument(
        "--approve-removals",
        metavar="REASON",
        help="record why an exceptional catalog shrink was reviewed",
    )
    update_app = update_commands.add_parser("app", help="check or update BlackForge")
    _app_options(update_app, legacy=False)


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    if args.update_command == "app":
        return _app_update(args, legacy=False)
    catalog = context.catalog
    backend = context.package_backend
    return _run_primary_update(args, catalog, backend)


SPEC = CommandSpec(
    "update",
    "update packages, repositories, catalog metadata, or BlackForge",
    configure,
    handle,
    mutation_cases=(("update", "packages"), ("update", "repositories")),
)


def configure_self_update(parser: argparse.ArgumentParser) -> None:
    _app_options(parser, legacy=True)


def handle_self_update(args: argparse.Namespace, context: CommandContext) -> int:
    return _app_update(args, legacy=True)


SELF_UPDATE_SPEC = CommandSpec(
    "self-update",
    "check for or securely apply a BlackForge release",
    configure_self_update,
    handle_self_update,
)


def _app_options(parser: argparse.ArgumentParser, *, legacy: bool) -> None:
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check",
        action="store_true",
        default=False if legacy else argparse.SUPPRESS,
        help="check only (also the default)",
    )
    mode.add_argument(
        "--apply", action="store_true", help="verify and install an available release"
    )
    mode.add_argument(
        "--rollback",
        action="store_true",
        default=argparse.SUPPRESS,
        help="select the previous verified user installation; preview with --dry-run",
    )


def _cancel_update(legacy: bool) -> int:
    if legacy:
        print("Cancelled.")
        return 1
    return 0


def _app_update(args: argparse.Namespace, *, legacy: bool) -> int:
    if getattr(args, "rollback", False):
        return _rollback(args, legacy=legacy)
    release = check_latest()
    if not args.apply or args.dry_run:
        payload = release.to_dict()
        emit_json(payload) if args.json else table(["Field", "Value"], payload.items())
        return 0
    if not args.yes and not _confirm(
        f"Update BlackForge {__version__} to {release.version}?"
    ):
        return _cancel_update(legacy)
    print(apply_release(release))
    return 0


def _rollback(args: argparse.Namespace, *, legacy: bool) -> int:
    from ..app_generations import rollback_app, rollback_preview
    from ..app_state import require_running_app, user_app_paths

    paths = user_app_paths()
    require_running_app(paths)
    plan = rollback_preview(paths)
    if args.dry_run:
        emit_json(plan) if args.json else table(["Field", "Value"], plan.items())
        return 0
    if not args.yes and not _confirm(
        f"Roll back BlackForge from {plan['from_version']} to {plan['to_version']}?"
    ):
        return _cancel_update(legacy)
    result = rollback_app(paths, expected=plan)
    emit_json(result) if args.json else table(["Field", "Value"], result.items())
    return 0

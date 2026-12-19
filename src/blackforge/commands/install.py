from __future__ import annotations

import argparse
from pathlib import Path

from ..backend import BackendError, PacmanBackend
from ..catalog import Catalog
from ..operations import OperationOptions
from ..output import emit_json
from ..planner import plan_install
from .common import _confirm, _retry_count
from .context import CommandContext, CommandSpec
from .package_support import (
    _display_plan,
    _execute_primary_plan,
    _recorded_package_operation,
    _requires_blackarch,
    _select_package_targets,
    _supports_plan_v2,
    _v2_reference,
)
from .setup import _repo_enable


def _run_install(
    args: argparse.Namespace, catalog: Catalog, backend: PacmanBackend
) -> int:
    names = _select_package_targets(args, catalog)
    needs_blackarch = _requires_blackarch(names)
    can_prepare_v2 = (
        _supports_plan_v2(backend)
        and backend.supported
        and (not needs_blackarch or backend.repo_enabled)
    )
    if can_prepare_v2:
        return _execute_primary_plan(
            "install",
            [_v2_reference(name) for name in names],
            backend,
            OperationOptions(
                dry_run=args.dry_run,
                assume_yes=args.yes,
                stage_downloads=(
                    bool(getattr(args, "stage_downloads", False))
                    or getattr(args, "retries", 0) > 0
                ),
                snapshot_policy=(
                    getattr(args, "snapshot_policy", None)
                    or ("required" if getattr(args, "snapshot", False) else "off")
                ),
                max_download_attempts=min(3, getattr(args, "retries", 0) + 1),
            ),
            as_json=args.json,
        )
    planning_backend = (
        backend
        if backend.supported and (not needs_blackarch or backend.repo_enabled)
        else None
    )
    plan = plan_install(names, backend=planning_backend, assume_yes=args.yes)
    if args.dry_run:
        setup_required = (
            getattr(args, "setup_repo", False)
            and _requires_blackarch(names)
            and not backend.repo_enabled
        )
        if args.json:
            emit_json(
                {
                    **plan.to_dict(),
                    "blackarch_repository_setup_required": setup_required,
                }
            )
            return 0
        if setup_required:
            print("Would enable the official BlackArch repository first.")
        _display_plan(plan, False)
        return 0
    backend.require_supported()
    if needs_blackarch and not backend.repo_enabled:
        if getattr(args, "setup_repo", False):
            setup_args = argparse.Namespace(
                strap_sha256=None,
                dry_run=False,
                yes=args.yes,
            )
            setup_result = _repo_enable(setup_args, backend)
            if setup_result != 0:
                return setup_result
            args.setup_repo = False
            return _run_install(args, catalog, backend)
        else:
            raise BackendError(
                "The [blackarch] repository is not enabled. Run `blackforge setup` "
                "once, or add `--setup-repo` to this install command."
            )
    plan = plan_install(names, backend=backend, assume_yes=args.yes)
    _display_plan(plan, False)
    if not args.yes and not _confirm(f"Install {len(names)} package(s) with pacman?"):
        print("Cancelled.")
        return 1
    return _recorded_package_operation(
        backend,
        "install",
        names,
        lambda: backend.install(names),
        retries=getattr(args, "retries", 0),
        snapshot_policy=(
            getattr(args, "snapshot_policy", None)
            or ("required" if getattr(args, "snapshot", False) else "off")
        ),
    )


def configure(parser: argparse.ArgumentParser) -> None:
    parser.description = (
        "Resolve reviewed package names, show the exact pacman transaction, "
        "then install after confirmation.\n\n"
        "Examples:\n"
        "  blackforge --dry-run install amass\n"
        "  blackforge install arch:nmap\n"
        "  blackforge -y install --setup-repo amass"
    )
    parser.formatter_class = argparse.RawDescriptionHelpFormatter
    parser.add_argument(
        "names",
        nargs="*",
        help="package names or source-qualified references such as arch:nmap",
    )
    parser.add_argument("--category", help="install all tools in a category")
    parser.add_argument(
        "--profile", type=Path, help="install packages stored in a profile"
    )
    parser.add_argument(
        "--retries",
        type=_retry_count,
        default=2,
        help="maximum retries for recognized network/download failures",
    )
    parser.add_argument(
        "--setup-repo",
        action="store_true",
        help="enable the official BlackArch repository first when needed",
    )
    parser.add_argument(
        "--snapshot",
        action="store_true",
        help="create a Snapper snapshot immediately before installation",
    )
    parser.add_argument(
        "--stage-downloads",
        action="store_true",
        help="download and verify packages before the final drift check",
    )
    parser.add_argument(
        "--snapshot-policy",
        choices=("off", "optional", "required"),
        default=None,
        help="bind an explicit snapshot policy into the reviewed plan",
    )


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    catalog = context.catalog
    backend = context.package_backend
    return _run_install(args, catalog, backend)


SPEC = CommandSpec(
    "install",
    "install BlackArch or curated official Arch packages",
    configure,
    handle,
    aliases=(
        "get",
        "add",
    ),
    mutation_cases=(("install", "arch:extra/nmap"),),
)

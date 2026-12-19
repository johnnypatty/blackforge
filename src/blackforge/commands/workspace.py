from __future__ import annotations

import argparse
import shutil
from pathlib import Path

from ..backend import BackendError, PacmanBackend
from ..lockfiles import compare_lock, create_lock, read_lock, sbom_from_lock
from ..operations import OperationOptions, PackageStateLock
from ..output import emit_json, table
from ..planner import plan_install
from ..transactions import TransactionJournal
from ..workspaces import (
    WORKSPACE_FILENAME,
    WorkspaceApplyServices,
    WorkspaceError,
    apply_workspace,
    apply_workspace_migration,
    build_workspace_manifest,
    create_workspace,
    plan_workspace_migration,
    read_workspace,
    workspace_artifact_path,
    workspace_targets,
    write_workspace_lock,
    write_workspace_sbom,
)
from .common import _confirm
from .context import CommandContext, CommandSpec
from .package_support import (
    _display_plan,
    _operation_result_exit_code,
    _recorded_package_operation,
    _requires_blackarch,
    _supports_plan_v2,
)


def _workspace_payload(root: Path) -> dict[str, object]:
    manifest = read_workspace(root)
    payload = manifest.to_dict()
    payload.setdefault("packages", list(manifest.packages))
    payload.setdefault("preset", manifest.preset)
    payload.update(
        {
            "path": str(root.resolve()),
            "manifest": str(root.resolve() / "blackforge.workspace.json"),
        }
    )
    return payload


def _handle_workspace(args: argparse.Namespace, backend: PacmanBackend) -> int:
    root = args.path.resolve()
    if args.workspace_command == "create":
        if args.dry_run:
            manifest_path = root / WORKSPACE_FILENAME
            if manifest_path.exists() and not args.force:
                raise WorkspaceError(f"Workspace already exists: {manifest_path}")
            manifest = build_workspace_manifest(
                root,
                args.packages,
                preset_id=args.preset,
                snapshot_policy=args.snapshot_policy,
            )
            payload = {
                **manifest.to_dict(),
                "packages": list(manifest.packages),
                "preset": manifest.preset,
                "operation": "workspace-create",
                "path": str(root),
                "saved": False,
            }
            emit_json(payload) if args.json else table(
                ["Field", "Value"], payload.items()
            )
            return 0
        create_workspace(
            root,
            args.packages,
            preset_id=args.preset,
            snapshot_policy=args.snapshot_policy,
            force=args.force,
        )
        payload = _workspace_payload(root)
        emit_json(payload) if args.json else print(f"Created workspace: {root}")
        return 0

    if args.workspace_command == "migrate":
        migration = plan_workspace_migration(root)
        payload = {
            "operation": "workspace-migrate",
            "path": str(root),
            "source_sha256": migration.source_sha256,
            "changed_fields": list(migration.changed_fields),
            "before": migration.before.to_dict(),
            "after": migration.after.to_dict(),
            "applied": False,
        }
        if args.dry_run:
            emit_json(payload) if args.json else table(
                ["Field", "Value"],
                (
                    ("Workspace", root),
                    ("Source SHA-256", migration.source_sha256),
                    ("Changed fields", ", ".join(migration.changed_fields)),
                    ("New schema", migration.after.schema_version),
                    ("Snapshot policy", migration.after.snapshot_policy),
                    ("Applied", False),
                ),
            )
            return 0
        if not args.yes and not _confirm(
            f"Migrate workspace {root} from schema 1 to schema 2?"
        ):
            print("Cancelled.")
            return 0
        migrated = apply_workspace_migration(root, migration)
        payload["after"] = migrated.to_dict()
        payload["applied"] = True
        emit_json(payload) if args.json else print(f"Migrated workspace: {root}")
        return 0

    manifest = read_workspace(root)
    if args.workspace_command == "show":
        payload = _workspace_payload(root)
        if args.json:
            emit_json(payload)
        else:
            table(
                ["Field", "Value"],
                (
                    ("name", manifest.name),
                    ("packages", len(manifest.packages)),
                    ("snapshot policy", manifest.snapshot_policy),
                    ("lockfile", manifest.lockfile),
                    ("SBOM", manifest.sbom),
                ),
            )
        return 0

    if args.workspace_command == "verify":
        backend.require_supported()
        lock_path = workspace_artifact_path(root, manifest.lockfile)
        result = compare_lock(read_lock(lock_path), backend.installed_packages())
        if args.json:
            emit_json(result)
        else:
            table(
                ["State", "Count"],
                (
                    ("matched", len(result["matched"])),
                    ("missing", len(result["missing"])),
                    ("version drift", len(result["version_drift"])),
                ),
            )
        return 0 if result["matches"] else 3

    targets = list(workspace_targets(manifest))
    needs_blackarch = _requires_blackarch(targets)
    planning_backend = (
        backend
        if backend.supported and (not needs_blackarch or backend.repo_enabled)
        else None
    )
    plan = plan_install(targets, backend=planning_backend, assume_yes=args.yes)
    if args.workspace_command == "plan" or args.dry_run:
        _display_plan(plan, args.json)
        return 0

    backend.require_supported()
    if needs_blackarch and not backend.repo_enabled:
        raise BackendError(
            "The [blackarch] repository is not enabled. Run `blackforge setup` first."
        )
    if _supports_plan_v2(backend) and shutil.which("pacman") is not None:
        lock_cache: dict[str, object] = {}
        names = [target.rsplit("/", 1)[-1] for target in targets]

        def build_lock_artifact(_operation):
            value = create_lock(backend, names)
            lock_cache.clear()
            lock_cache.update(value)
            return value

        def build_sbom_artifact(_operation, format_name: str):
            value = lock_cache or build_lock_artifact(_operation)
            return sbom_from_lock(value, format_name)

        outcome = apply_workspace(
            root,
            services=WorkspaceApplyServices(
                backend=backend,
                journal=TransactionJournal(),
                state_lock=PackageStateLock(OperationOptions().state_lock_path),
                build_lock=build_lock_artifact,
                build_cyclonedx=lambda operation: build_sbom_artifact(
                    operation, "cyclonedx"
                ),
                build_spdx=lambda operation, workspace: (
                    build_sbom_artifact(operation, "spdx")
                    if workspace.artifacts.spdx_sbom is not None
                    else None
                ),
            ),
            options=OperationOptions(
                assume_yes=args.yes,
                snapshot_policy={
                    "when-available": "optional",
                    "optional": "optional",
                    "required": "required",
                }.get(manifest.snapshot_policy, "off"),
            ),
            confirmer=_confirm,
        )
        if outcome.status != "completed":
            return _operation_result_exit_code(outcome)
        loaded = read_workspace(root)
        payload = {
            "operation": "workspace-apply",
            "packages": len(targets),
            "plan_schema": outcome.plan.schema_version,
            "plan_digest": outcome.plan.digest,
            "transaction_phase": outcome.record.phase if outcome.record else None,
            "lockfile": str(workspace_artifact_path(root, loaded.lockfile)),
            "sbom": str(workspace_artifact_path(root, loaded.sbom)),
        }
        emit_json(payload) if args.json else table(
            ["Artifact", "Path"], payload.items()
        )
        return 0
    if not args.json:
        _display_plan(plan, False)
    if not args.yes and not _confirm(
        f"Install {len(targets)} workspace package(s) with pacman?"
    ):
        print("Cancelled.")
        return 1
    result = _recorded_package_operation(
        backend,
        "install",
        targets,
        lambda: backend.install(targets),
        snapshot_policy={
            "when-available": "optional",
            "optional": "optional",
            "required": "required",
        }.get(manifest.snapshot_policy, "off"),
    )
    if result != 0:
        return result
    names = [target.rsplit("/", 1)[-1] for target in targets]
    lock_value = create_lock(backend, names)
    sbom_value = sbom_from_lock(lock_value, "cyclonedx")
    lock_path = write_workspace_lock(root, manifest, lock_value)
    sbom_path = write_workspace_sbom(
        root,
        manifest,
        sbom_value,
    )
    payload = {
        "operation": "workspace-apply",
        "packages": len(targets),
        "plan": plan.to_dict(),
        "lockfile": str(lock_path),
        "sbom": str(sbom_path),
    }
    emit_json(payload) if args.json else table(["Artifact", "Path"], payload.items())
    return 0


def configure(parser: argparse.ArgumentParser) -> None:
    workspace_commands = parser.add_subparsers(dest="workspace_command", required=True)
    workspace_create = workspace_commands.add_parser(
        "create", help="create a data-only workspace manifest"
    )
    workspace_create.add_argument("path", type=Path)
    workspace_create.add_argument("packages", nargs="*")
    workspace_create.add_argument("--preset", help="reviewed community preset ID")
    workspace_create.add_argument(
        "--snapshot-policy",
        choices=("off", "when-available"),
        default="off",
    )
    workspace_create.add_argument("--force", action="store_true")
    for name, help_text in (
        ("show", "validate and show a workspace manifest"),
        ("plan", "show the non-mutating installation plan"),
        ("verify", "compare the saved lock with installed packages"),
    ):
        action = workspace_commands.add_parser(name, help=help_text)
        action.add_argument("path", type=Path)
    workspace_apply = workspace_commands.add_parser(
        "apply", help="install a workspace and write its lock and SBOM"
    )
    workspace_apply.add_argument("path", type=Path)
    workspace_apply.add_argument(
        "--apply",
        action="store_true",
        help="install after review; plan-only by default",
    )
    workspace_migrate = workspace_commands.add_parser(
        "migrate",
        help="preview and explicitly migrate a schema-v1 workspace",
    )
    workspace_migrate.add_argument("path", type=Path)


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    backend = context.backend
    return _handle_workspace(args, backend)


SPEC = CommandSpec(
    "workspace",
    "create, plan, apply, and verify reproducible tool workspaces",
    configure,
    handle,
    mutation_cases=(("workspace", "apply", "lab"),),
)

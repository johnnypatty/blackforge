from __future__ import annotations

import argparse
from pathlib import Path

from ..lockfiles import read_lock
from ..output import command_preview, emit_json, table
from ..snapshots import create_snapshot, pacman_cache_rollback_plan, snapshot_status
from .context import CommandContext, CommandSpec


def _handle_snapshot(args: argparse.Namespace) -> int:
    if args.snapshot_command == "status":
        value = snapshot_status().to_dict()
        emit_json(value) if args.json else table(["Check", "Value"], value.items())
        return 0 if value["ready"] else 2
    if args.snapshot_command == "create":
        result = create_snapshot(
            args.description, apply=args.apply and not args.dry_run
        )
        payload = {
            "command": result.args,
            "planned": result.planned,
            "snapshot_id": result.stdout.strip() or None,
        }
        emit_json(payload) if args.json else table(["Field", "Value"], payload.items())
        return 0
    lock = read_lock(args.lockfile)
    versions = {
        str(item["name"]): str(item["version"])
        for item in lock["packages"]
        if isinstance(item, dict)
    }
    value = pacman_cache_rollback_plan(versions, cache=args.cache)
    emit_json(value) if args.json else table(
        ["Field", "Value"],
        (
            ("complete", value["complete"]),
            ("archives", len(value["archives"])),
            ("missing", len(value["missing"])),
            (
                "command",
                command_preview(value["command"])
                if value["command"]
                else "unavailable",
            ),
        ),
    )
    return 0 if value["complete"] else 2


def configure(parser: argparse.ArgumentParser) -> None:
    snapshot_commands = parser.add_subparsers(dest="snapshot_command", required=True)
    snapshot_commands.add_parser("status", help="check Btrfs and Snapper readiness")
    snapshot_create = snapshot_commands.add_parser(
        "create", help="plan or create one Snapper snapshot"
    )
    snapshot_create.add_argument("--description", default="BlackForge manual snapshot")
    snapshot_create.add_argument(
        "--apply", action="store_true", help="create the snapshot; plan-only by default"
    )
    snapshot_rollback = snapshot_commands.add_parser(
        "rollback-plan", help="find exact versions in pacman's cache"
    )
    snapshot_rollback.add_argument(
        "lockfile", type=Path, help="BlackForge lockfile with desired versions"
    )
    snapshot_rollback.add_argument(
        "--cache", type=Path, default=Path("/var/cache/pacman/pkg")
    )


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    return _handle_snapshot(args)


SPEC = CommandSpec(
    "snapshot",
    "detect Snapper, create snapshots, or plan cache-based rollback",
    configure,
    handle,
)

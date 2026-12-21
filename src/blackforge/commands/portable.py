"""Portable discovery and offline workspace comparisons, without a package backend."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .. import passport
from ..output import emit_json, table
from ..package_mappings import DEFAULT_REFERENCES
from ..platform_support import native_supported, system_info
from ..workspaces import WorkspaceError

COMMANDS = ("system", "compatibility", "passport")


def register(commands: argparse._SubParsersAction) -> None:
    commands.add_parser(
        "system", help="identify the host and available BlackForge capabilities"
    )
    compatibility = commands.add_parser(
        "compatibility", help="compare packages with a target distro"
    )
    compatibility.add_argument(
        "references", nargs="*", help="source-qualified workspace references"
    )
    compatibility.add_argument(
        "--distro", help="target distribution ID (default: this host)"
    )
    parser = commands.add_parser(
        "passport", help="export and compare portable workspace inventories"
    )
    actions = parser.add_subparsers(dest="passport_command", required=True)
    export = actions.add_parser(
        "export", help="export package identities without paths or credentials"
    )
    export.add_argument("workspace", type=Path, nargs="?", default=Path("."))
    export.add_argument(
        "--output", type=Path, help="create a new file (default: print JSON)"
    )
    check = actions.add_parser(
        "check", help="inspect an inventory using reviewed mappings and local APT or DNF5 caches"
    )
    check.add_argument("input", type=Path, nargs="?", default=Path("."))
    check.add_argument("--distro", help="target distribution ID (default: this host)")
    diff = actions.add_parser("diff", help="compare two inventories offline")
    diff.add_argument("before", type=Path, help="original passport file or workspace")
    diff.add_argument("after", type=Path, help="updated passport file or workspace")


def check_mode(args: argparse.Namespace) -> None:
    """Fail closed for unknown commands in explicit read-only mode."""
    if (
        getattr(args, "mirror_command", None) == "apply"
        and not getattr(args, "dry_run", False)
        and not native_supported()
    ):
        raise ValueError("Changing BlackArch mirrors requires Arch Linux with pacman.")
    if not getattr(args, "read_only", False):
        return
    command = args.command
    allowed = command in {
        "help",
        "version",
        "list",
        "names",
        "search",
        "categories",
        "show",
        "info",
        "maintenance",
        "system",
        "compatibility",
        "completion",
        "passport",
        "status",
        "check",
    }
    if command == "workspace":
        allowed = args.workspace_command == "show"
    if command == "setup":
        allowed = args.setup_command == "check"
    if command == "doctor":
        allowed = not args.fix and not args.install_completions
    if command in {"sync", "update-catalog", "update"}:
        allowed = getattr(args, "diff", False) or (
            getattr(args, "check", False)
            and getattr(args, "update_command", "catalog") == "catalog"
        )
    if not allowed or getattr(args, "output", None) is not None:
        raise ValueError(
            "Read-only mode blocked this action. Nothing changed. Try blackforge system."
        )


def handle(args: argparse.Namespace) -> int:
    try:
        if args.command == "system":
            info = system_info()
            if args.json:
                emit_json(info)
            else:
                table(["Host", "Value"], info.items())
            return 0
        if args.command == "passport" and args.passport_command == "export":
            data = passport.export_workspace(args.workspace)
            if args.output and not args.dry_run:
                passport.save_new(args.output, data)
            emit_json(data)
            return 0
        if args.command == "passport" and args.passport_command == "diff":
            changes = passport.diff(args.before, args.after)
            if args.json:
                emit_json(changes)
            else:
                for group in ("added", "removed"):
                    for identity in changes[group]:
                        print(f"{group}: {identity}")
                print(f"unchanged: {changes['counts']['unchanged']}")
            return 0
        if args.command == "passport":
            references = passport.read_inventory(args.input)
        else:
            references = args.references or DEFAULT_REFERENCES
        result = passport.compare(references, args.distro)
        if args.json:
            emit_json(result)
        else:
            print(f"ForgePassport | {result['target']} | {result['basis']}")
            table(
                ["Workspace", "Target", "Assessment", "Availability", "Version"],
                (
                    (
                        row["reference"],
                        row["package"] or "-",
                        row["status"],
                        row["availability"],
                        row["version"] or "-",
                    )
                    for row in result["entries"]
                ),
            )
            for row in result["entries"]:
                if row["split_note"]:
                    print(f"{row['reference']}: {row['split_note']}")
            print(result["note"])
        return 0
    except (ValueError, OSError, WorkspaceError) as exc:
        if getattr(args, "passport_command", None) == "diff":
            message = "Cannot compare inventories. Check both passport files or workspaces."
        else:
            message = f"Cannot process inventory: {exc}"
        if args.json:
            emit_json(
                {"error": {"kind": "inventory", "message": message, "exit_code": 2}}
            )
        else:
            print(message, file=sys.stderr)
        return 2

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from ..integrations import packagekit_status, write_systemd_units
from ..output import emit_json, table
from ..sources import bundled_arch_catalog
from .context import CommandContext, CommandSpec


def configure(parser: argparse.ArgumentParser) -> None:
    integration_commands = parser.add_subparsers(
        dest="integration_command", required=True
    )
    systemd = integration_commands.add_parser(
        "systemd", help="generate an optional disabled user timer"
    )
    systemd.add_argument("path", type=Path, help="destination directory")
    integration_commands.add_parser(
        "packagekit", help="emit PackageKit-style package IDs and status values"
    )


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    catalog = context.catalog
    backend = context.package_backend
    if args.integration_command == "systemd":
        if args.dry_run:
            value = {
                "service": str(args.path / "blackforge-update.service"),
                "timer": str(args.path / "blackforge-update.timer"),
                "saved": False,
            }
        else:
            executable = shutil.which("blackforge") or str(Path(sys.argv[0]).resolve())
            service, timer = write_systemd_units(
                args.path,
                executable=executable,
            )
            value = {"service": str(service), "timer": str(timer), "saved": True}
        if args.json:
            emit_json(value)
        else:
            table(
                ["File", "Path"],
                (("service", value["service"]), ("timer", value["timer"])),
            )
            print(
                "Enable manually after review: systemctl --user enable --now blackforge-update.timer"
            )
        return 0
    emit_json(packagekit_status(backend, catalog, bundled_arch_catalog()))
    return 0


SPEC = CommandSpec(
    "integration",
    "generate systemd files or PackageKit-compatible status JSON",
    configure,
    handle,
)

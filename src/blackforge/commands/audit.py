from __future__ import annotations

import argparse
from pathlib import Path

from ..audit import audit_host
from ..output import emit_json, table
from ..storage import atomic_write_json
from .context import CommandContext, CommandSpec


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--output",
        type=Path,
        help="save the complete JSON report",
    )


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    backend = context.backend
    value = audit_host(backend)
    payload = value.to_dict()
    if args.output and not args.dry_run:
        atomic_write_json(args.output, payload)
    if args.json:
        emit_json(payload)
    else:
        states = payload["states"]
        table(
            ["State", "Count"],
            (
                ("outdated", len(states["outdated"])),
                ("vulnerable", len(states["vulnerable"])),
                ("unavailable", len(states["unavailable"])),
                ("keyring healthy", payload["keyring"]["healthy"]),
            ),
        )
        if not payload["arch_audit"]["available"]:
            print("\nAdvisory helper: " + str(payload["arch_audit"]["note"]))
    return value.exit_code


SPEC = CommandSpec(
    "audit",
    "audit outdated, vulnerable, unavailable, and keyring states",
    configure,
    handle,
)

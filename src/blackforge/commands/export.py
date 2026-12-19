from __future__ import annotations

import argparse
import csv
import io
from pathlib import Path

from ..storage import atomic_write_text
from .context import CommandContext, CommandSpec


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("path", type=Path, help="destination file")
    parser.add_argument(
        "--format",
        choices=("json", "csv"),
        default="json",
        help="output format (default: json)",
    )


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    catalog = context.catalog
    if not args.dry_run:
        if args.format == "json":
            catalog.write(args.path)
        else:
            handle = io.StringIO(newline="")
            writer = csv.DictWriter(
                handle,
                fieldnames=[
                    "name",
                    "version",
                    "description",
                    "category",
                    "website",
                ],
            )
            writer.writeheader()
            writer.writerows(tool.to_dict() for tool in catalog.tools)
            atomic_write_text(args.path, handle.getvalue())
    print(
        f"Would export {len(catalog.tools)} tools to {args.path}"
        if args.dry_run
        else f"Exported {len(catalog.tools)} tools to {args.path}"
    )
    return 0


SPEC = CommandSpec("export", "export the catalog as JSON or CSV", configure, handle)

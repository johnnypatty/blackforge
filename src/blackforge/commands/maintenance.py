from __future__ import annotations

import argparse

from ..catalog import Catalog
from ..maintenance import (
    MaintenanceError,
    load_bundled_maintenance,
    observation_freshness,
)
from ..output import emit_json, table
from .common import _positive_int
from .context import CommandContext, CommandSpec


def _handle_maintenance(args: argparse.Namespace, catalog: Catalog) -> int:
    snapshot = load_bundled_maintenance(stale_years=args.stale_years, required=True)
    records = [(name, snapshot.for_tool(name)) for name in catalog.by_name]
    if args.maintenance_command == "summary":
        counts = {"current": 0, "stale": 0, "unknown": 0, "archived": 0}
        freshness_counts = {"fresh": 0, "expired": 0, "unknown": 0}
        for _, evidence in records:
            counts[evidence.status.value] += 1
            freshness_counts[observation_freshness(evidence.checked_at)] += 1
        payload = {
            "catalog_tools": len(records),
            "recently_maintained": counts["current"],
            "needs_attention": len(records) - counts["current"],
            **counts,
            "cutoff_years": args.stale_years,
            "generated_at": (
                snapshot.generated_at.isoformat() if snapshot.generated_at else None
            ),
            "observation_freshness": freshness_counts,
        }
        if args.json:
            emit_json(payload)
        else:
            rows = [
                (key, value)
                for key, value in payload.items()
                if key != "observation_freshness"
            ]
            rows.extend(
                (f"observation_{key}", value) for key, value in freshness_counts.items()
            )
            table(["Maintenance view", "Tools"], rows)
        return 0
    if args.status == "current" and args.group not in {None, "current"}:
        raise MaintenanceError("Status 'current' belongs to --group current")
    if args.status in {"stale", "unknown", "archived"} and args.group not in {
        None,
        "attention",
    }:
        raise MaintenanceError(f"Status {args.status!r} belongs to --group attention")
    group = args.group
    if group is None:
        group = "current" if args.status == "current" else "attention"
    required_group = "current" if group == "current" else "needs-attention"
    selected = [
        (name, evidence)
        for name, evidence in records
        if evidence.top_group == required_group
        and (args.status is None or evidence.status.value == args.status)
    ][: args.limit]
    payload = [
        {
            "name": name,
            "category": catalog.by_name[name].category,
            **evidence.to_dict(),
        }
        for name, evidence in selected
    ]
    if args.json:
        emit_json(payload)
    else:
        table(
            [
                "Name",
                "Historical status",
                "Freshness",
                "Checked",
                "Last activity",
                "Category",
                "Evidence",
            ],
            (
                (
                    item["name"],
                    item["status"],
                    item["freshness"],
                    item["checked_at"] or "unknown",
                    item["last_activity_at"] or "unknown",
                    item["category"],
                    item["evidence_url"] or "-",
                )
                for item in payload
            ),
        )
    return 0


def configure(parser: argparse.ArgumentParser) -> None:
    maintenance_commands = parser.add_subparsers(
        dest="maintenance_command",
        required=True,
    )
    maintenance_summary = maintenance_commands.add_parser(
        "summary",
        help="show maintenance-evidence counts",
    )
    maintenance_summary.add_argument(
        "--stale-years",
        choices=(3, 5),
        type=int,
        default=3,
        help="activity cutoff in years (default: 3)",
    )
    maintenance_list = maintenance_commands.add_parser(
        "list",
        help="list tools by maintenance group or evidence status",
    )
    maintenance_list.add_argument(
        "--group",
        choices=("current", "attention"),
        default=None,
        help="top-level group (default: attention)",
    )
    maintenance_list.add_argument(
        "--status",
        choices=("current", "stale", "unknown", "archived"),
        help="filter by historical activity status (not observation freshness)",
    )
    maintenance_list.add_argument(
        "--stale-years",
        choices=(3, 5),
        type=int,
        default=3,
        help="activity cutoff in years (default: 3)",
    )
    maintenance_list.add_argument(
        "--limit",
        type=_positive_int,
        default=100,
        help="maximum rows to show (default: 100)",
    )


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    catalog = context.catalog
    return _handle_maintenance(args, catalog)


SPEC = CommandSpec(
    "maintenance",
    "browse Recently maintained and Needs attention tool groups",
    configure,
    handle,
)

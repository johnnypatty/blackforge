from __future__ import annotations

import argparse

from ..backend import PacmanBackend
from ..catalog import Catalog
from ..maintenance import load_bundled_maintenance
from ..models import Tool
from ..output import emit_json, table
from ..sources import resolve_arch_tool
from .context import CommandContext, CommandSpec


def _show_tool_info(
    reference: str,
    catalog: Catalog,
    backend: PacmanBackend,
    as_json: bool,
) -> int:
    installed_version: str | None = None
    if backend.supported:
        installed_version = backend.installed_packages().get(
            reference.split("/", 1)[-1].split(":", 1)[-1]
        )
    blackarch_name = reference.removeprefix("blackarch:")
    retired = next(
        (
            event
            for event in reversed(catalog.retirement_history)
            if event["name"].casefold() == blackarch_name.casefold()
            and event["returned_at"] is None
        ),
        None,
    )
    if retired is not None:
        retired_tool = retired["tool"]
        assert isinstance(retired_tool, dict)
        tool = Tool.from_dict(retired_tool)
        payload: dict[str, object] = {
            **tool.to_dict(),
            "source": "BlackArch",
            "repository": "blackarch",
            "package_target": tool.name,
            "installed_version": installed_version,
            "install_state": "installed" if installed_version else "not-installed",
            "catalog_status": "retired",
            "installable": False,
            "last_seen_at": retired["last_seen_at"],
            "retired_at": retired["retired_at"],
            "maintenance": {
                "status": "retired",
                "freshness": "unknown",
                "last_activity_at": None,
                "checked_at": None,
                "last_attempt_at": None,
                "observation_error": "",
                "evidence_url": tool.website,
                "note": (
                    "Retired catalog metadata is historical and does not establish "
                    "current availability or runtime compatibility."
                ),
            },
            "maintenance_note": (
                "Upstream activity evidence is not a runtime compatibility test."
            ),
        }
    elif blackarch_name in catalog.by_name:
        tool = catalog.by_name[blackarch_name]
        evidence = load_bundled_maintenance().for_tool(tool.name)
        payload: dict[str, object] = {
            **tool.to_dict(),
            "source": "BlackArch",
            "repository": "blackarch",
            "package_target": tool.name,
            "installed_version": installed_version,
            "install_state": "installed" if installed_version else "not-installed",
            "maintenance": evidence.to_dict(),
            "maintenance_note": (
                "Upstream activity evidence is not a runtime compatibility test."
            ),
        }
    else:
        tool = resolve_arch_tool(reference)
        payload = {
            **tool.to_dict(),
            "source": tool.source_label,
            "installed_version": installed_version,
            "install_state": "installed" if installed_version else "not-installed",
            "maintenance": {
                "status": "unknown",
                "top_group": "needs-attention",
                "freshness": "unknown",
                "last_activity_at": None,
                "checked_at": None,
                "last_attempt_at": None,
                "observation_error": "",
                "evidence_url": tool.official_url,
                "evidence_kind": "official-arch-package-metadata",
                "confidence": "high",
                "note": (
                    "Official Arch package availability does not establish upstream "
                    "maintenance activity or runtime compatibility."
                ),
            },
        }
    if as_json:
        emit_json(payload)
        return 0
    maintenance = payload["maintenance"]
    assert isinstance(maintenance, dict)
    rows = [
        ("Name", payload["name"]),
        ("Source", payload["source"]),
        ("Repository", payload["repository"]),
        ("Catalog status", payload.get("catalog_status", "active")),
        ("Installable", "yes" if payload.get("installable", True) else "no"),
        ("Version", payload["version"]),
        ("Installed", payload["installed_version"] or "no"),
        (
            "Category",
            payload.get("category") or ", ".join(payload.get("categories", [])),
        ),
        (
            "Maintenance",
            (
                f"{maintenance.get('status', 'unknown')} / "
                f"{maintenance.get('freshness', 'unknown')}"
            ),
        ),
        ("Evidence checked", maintenance.get("checked_at") or "unknown"),
        ("Last activity", maintenance.get("last_activity_at") or "unknown"),
        ("Last seen", payload.get("last_seen_at") or "-"),
        ("Retired", payload.get("retired_at") or "-"),
        ("Evidence", maintenance.get("evidence_url") or "-"),
        ("Website", payload.get("website") or "-"),
        ("Description", payload["description"]),
    ]
    table(["Field", "Value"], rows)
    return 0


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("name", help="package name, optionally source-qualified")


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    catalog = context.catalog
    backend = context.package_backend
    return _show_tool_info(args.name, catalog, backend, args.json)


SPEC = CommandSpec(
    "show",
    "show detailed package, source, and maintenance information",
    configure,
    handle,
    aliases=("info",),
)

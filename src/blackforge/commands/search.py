from __future__ import annotations

import argparse

from ..aur import search_aur
from ..catalog import CatalogError
from ..output import emit_json, table
from ..sources import SourceError, bundled_arch_catalog, list_arch_tools
from .common import _boolean_filter, _display_tools, _positive_int
from .context import CommandContext, CommandSpec
from .install_center_support import _build_install_center_controller


def configure_list(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--category", help="filter by one exact category")
    parser.add_argument(
        "--source",
        choices=("all", "blackarch", "arch"),
        default="all",
        help="select BlackArch, curated official Arch, or both",
    )
    parser.add_argument(
        "--limit",
        type=_positive_int,
        default=100,
        help="maximum rows to show (default: 100)",
    )


def handle_list(args: argparse.Namespace, context: CommandContext) -> int:
    catalog = context.catalog
    tools: list = []
    if args.source in {"all", "blackarch"}:
        if args.category and args.category not in catalog.categories:
            blackarch_tools = []
        else:
            blackarch_tools = (
                catalog.categories[args.category] if args.category else catalog.tools
            )
        tools.extend(blackarch_tools)
    if args.source in {"all", "arch"}:
        try:
            tools.extend(list_arch_tools(category=args.category))
        except SourceError:
            if args.source == "arch":
                raise
    if args.category and not tools:
        raise CatalogError(f"Unknown or empty category: {args.category}")
    _display_tools(tools[: args.limit], args.json)
    return 0


LIST_SPEC = CommandSpec("list", "list catalog tools", configure_list, handle_list)


def configure_names(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--prefix", default="", help="keep names with this prefix")
    parser.add_argument("--category", help="print names from one exact category")
    parser.add_argument(
        "--categories",
        action="store_true",
        help="print category names instead of package names",
    )


def handle_names(args: argparse.Namespace, context: CommandContext) -> int:
    catalog = context.catalog
    prefix = args.prefix.casefold()
    if args.categories:
        values = [
            *catalog.categories,
            *bundled_arch_catalog().categories,
        ]
    else:
        tools = (
            catalog.categories.get(args.category, [])
            if args.category
            else catalog.tools
        )
        arch_tools = (
            list_arch_tools(category=args.category)
            if args.category in bundled_arch_catalog().categories
            else ([] if args.category else list_arch_tools())
        )
        if (
            args.category
            and args.category not in catalog.categories
            and args.category not in bundled_arch_catalog().categories
        ):
            raise CatalogError(f"Unknown category: {args.category}")
        values = [tool.name for tool in tools]
        values.extend(tool.name for tool in arch_tools)
    for value in values:
        if value.casefold().startswith(prefix):
            print(value)
    return 0


NAMES_SPEC = CommandSpec(
    "names",
    "print package or category names for scripts and shell completion",
    configure_names,
    handle_names,
)


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("query", nargs="*", help="zero or more search terms")
    parser.add_argument("--category", help="restrict results to one category")
    parser.add_argument(
        "--source",
        choices=("all", "blackarch", "arch", "official-arch", "aur-metadata"),
        default="all",
        help="select BlackArch, curated official Arch, or both",
    )
    parser.add_argument(
        "--installed",
        choices=("all", "yes", "no", "unknown"),
        default="all",
    )
    parser.add_argument(
        "--available",
        choices=("all", "yes", "no", "unknown"),
        default="all",
    )
    parser.add_argument(
        "--maintenance",
        choices=("all", "current", "stale", "archived", "unknown"),
        default="all",
        help="filter historical upstream activity status (not observation freshness)",
    )
    parser.add_argument(
        "--limit",
        type=_positive_int,
        default=50,
        help="maximum matches to show (default: 50)",
    )


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    catalog = context.catalog
    backend = context.package_backend
    query = " ".join(args.query)
    if (
        args.category
        and args.category not in catalog.categories
        and args.category not in bundled_arch_catalog().categories
    ):
        raise CatalogError(f"Unknown category: {args.category}")
    if args.source == "aur-metadata":
        if not query:
            raise CatalogError("A search query is required for AUR metadata")
        values = search_aur(query, limit=args.limit)
        payload = [
            {
                **item,
                "identity": f"aur-metadata:{item['name']}",
                "source": "AUR metadata only",
                "installable": False,
            }
            for item in values
        ]
        if args.json:
            emit_json(payload)
        else:
            table(
                ["Name", "Version", "Source", "Installable", "Description"],
                (
                    (
                        item["name"],
                        item["version"],
                        item["source"],
                        "no",
                        item["description"],
                    )
                    for item in payload
                ),
            )
        return 0 if payload else 1
    filters = {
        key: value
        for key, value in (
            (
                "source",
                "official-arch" if args.source == "arch" else args.source,
            ),
            ("category", args.category or "all"),
            ("installed", args.installed),
            ("available", args.available),
            ("maintenance", args.maintenance),
        )
        if value != "all"
    }
    controller = _build_install_center_controller(catalog, backend)
    candidates = list(controller.services.search(query, filters))[: args.limit]
    payload = [
        {
            "name": item.name,
            "identity": item.identity,
            "version": item.version or "",
            "source": (
                f"Arch/{item.repository}"
                if item.source == "official-arch"
                else "BlackArch"
            ),
            "source_id": item.source,
            "repository": item.repository,
            "package_target": f"{item.repository}/{item.name}",
            "category": ", ".join(item.categories),
            "description": item.description,
            "installed": item.installed,
            "available": item.available,
            "maintenance": item.maintenance_status,
            "maintenance_freshness": item.maintenance_freshness,
            "maintenance_checked_at": item.maintenance_checked_at,
            "installable": item.installable,
        }
        for item in candidates
    ]
    if args.json:
        emit_json(payload)
    else:
        table(
            [
                "Identity",
                "Version",
                "Installed",
                "Available",
                "Maintenance",
                "Description",
            ],
            (
                (
                    item["identity"],
                    item["version"],
                    _boolean_filter(item["installed"]),
                    _boolean_filter(item["available"]),
                    (
                        f"{item['maintenance']} / "
                        f"{item['maintenance_freshness']} "
                        f"(checked "
                        f"{item['maintenance_checked_at'] or 'unknown'})"
                    ),
                    item["description"],
                )
                for item in payload
            ),
        )
    return 0 if payload else 1


SPEC = CommandSpec(
    "search", "search names, descriptions, and categories", configure, handle
)


def configure_categories(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--source",
        choices=("all", "blackarch", "arch"),
        default="all",
        help="select BlackArch, curated official Arch, or both",
    )


def handle_categories(args: argparse.Namespace, context: CommandContext) -> int:
    catalog = context.catalog
    values: list[dict[str, object]] = []
    if args.source in {"all", "blackarch"}:
        values.extend(
            {
                "source": "BlackArch",
                "category": name,
                "tools": len(tools),
            }
            for name, tools in catalog.categories.items()
        )
    if args.source in {"all", "arch"}:
        values.extend(
            {
                "source": "Arch",
                "category": name,
                "tools": len(tools),
            }
            for name, tools in bundled_arch_catalog().categories.items()
        )
    if args.json:
        emit_json(values)
    else:
        table(
            ["Source", "Category", "Tools"],
            ((item["source"], item["category"], item["tools"]) for item in values),
        )
    return 0


CATEGORIES_SPEC = CommandSpec(
    "categories",
    "list categories and package counts",
    configure_categories,
    handle_categories,
)

#!/usr/bin/env python3
"""Build a deterministic BlackForge catalog snapshot from BlackArch tools.html."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _has_changes(payload: dict[str, object]) -> bool:
    reconciliation = payload["reconciliation"]
    assert isinstance(reconciliation, dict)
    counts = reconciliation["counts"]
    assert isinstance(counts, dict)
    return any(int(counts[name]) for name in ("added", "removed", "changed"))


def _print_reconciliation(payload: dict[str, object], *, as_json: bool) -> None:
    if as_json:
        import json

        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return
    reconciliation = payload["reconciliation"]
    assert isinstance(reconciliation, dict)
    counts = reconciliation["counts"]
    assert isinstance(counts, dict)
    print(f"Catalog path: {payload['path']}")
    print(f"Tools: {payload['tools']}")
    print(f"Saved: {payload['saved']}")
    print(
        "Changes: "
        f"added={counts['added']}, removed={counts['removed']}, changed={counts['changed']}"
    )
    for section in ("added", "removed"):
        values = reconciliation[section]
        assert isinstance(values, list)
        for tool in values:
            assert isinstance(tool, dict)
            print(f"{section[:-1].capitalize()}: {tool['name']}")
    changed = reconciliation["changed"]
    assert isinstance(changed, list)
    for change in changed:
        assert isinstance(change, dict)
        fields = change["fields"]
        assert isinstance(fields, dict)
        for field, value in fields.items():
            assert isinstance(value, dict)
            print(
                f"Changed: {change['name']} {field}: "
                f"{value['before']} -> {value['after']}"
            )


def main() -> int:
    sys.path.insert(0, str(ROOT / "src"))
    from blackforge.catalog import (
        CATALOG_URL,
        Catalog,
        CatalogError,
        bundled_catalog,
        download_catalog,
        parse_catalog_html,
    )
    from blackforge.catalog_updates import refresh_catalog

    parser = argparse.ArgumentParser()
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--html", type=Path, help="parse a previously downloaded page")
    source.add_argument("--url", default=CATALOG_URL, help="catalog URL")
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "src" / "blackforge" / "data" / "tools.json",
    )
    parser.add_argument("--expect-minimum", type=int, default=2500)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check",
        action="store_true",
        help="exit nonzero if tool metadata differs; do not rewrite the snapshot",
    )
    mode.add_argument(
        "--diff",
        action="store_true",
        help="print all metadata differences; do not rewrite the snapshot",
    )
    parser.add_argument("--json", action="store_true", help="emit the reconciliation report as JSON")
    parser.add_argument(
        "--approve-removals",
        metavar="REASON",
        help="record why an exceptional catalog shrink was reviewed",
    )
    args = parser.parse_args()

    if args.html:
        catalog = parse_catalog_html(
            args.html.read_bytes(),
            source=CATALOG_URL,
            minimum_rows=args.expect_minimum,
        )
    else:
        catalog = download_catalog(args.url)
    previous = Catalog.read(args.output) if args.output.exists() else bundled_catalog()
    try:
        payload = refresh_catalog(
            previous,
            catalog,
            args.output,
            dry_run=args.check or args.diff,
            approval_reason=args.approve_removals,
            minimum_rows=args.expect_minimum,
        )
    except CatalogError as exc:
        parser.error(str(exc))
    _print_reconciliation(payload, as_json=args.json)
    return 1 if args.check and _has_changes(payload) else 0


if __name__ == "__main__":
    raise SystemExit(main())

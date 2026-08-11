#!/usr/bin/env python3
"""Refresh and deterministically build the reviewed official-Arch catalog."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _fetch_one(name: str, endpoint: str) -> dict[str, object]:
    url = endpoint + "?" + urllib.parse.urlencode({"name": name})
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "BlackForge-Catalog/0.6"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        final = urlsplit(response.geturl())
        if final.scheme != "https" or final.hostname != "archlinux.org":
            raise RuntimeError(f"Untrusted official package redirect for {name}")
        payload = response.read(MAX_RESPONSE_BYTES + 1)
    if len(payload) > MAX_RESPONSE_BYTES:
        raise RuntimeError(f"Official package response is too large for {name}")
    value = json.loads(payload)
    matches = [
        item
        for item in value.get("results", [])
        if item.get("pkgname") == name
        and str(item.get("repo", "")).casefold() in {"core", "extra", "multilib"}
    ]
    if len(matches) != 1:
        raise RuntimeError(f"Expected one supported official package for {name}")
    source = matches[0]
    fields = (
        "pkgname",
        "repo",
        "arch",
        "pkgver",
        "pkgrel",
        "epoch",
        "pkgdesc",
        "url",
        "filename",
    )
    return {field: source.get(field) for field in fields}


def _refresh(names: tuple[str, ...], endpoint: str) -> dict[str, object]:
    packages = [_fetch_one(name, endpoint) for name in names]
    return {
        "schema_version": 1,
        "endpoint": endpoint,
        "fetched_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "response_sha256": hashlib.sha256(_canonical_json(packages)).hexdigest(),
        "packages": packages,
    }


def _arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--metadata",
        type=Path,
        default=ROOT / "tests" / "fixtures" / "arch_packages_v06.json",
    )
    parser.add_argument(
        "--reviews",
        type=Path,
        default=ROOT / "catalog" / "official_arch_reviews.json",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "src" / "blackforge" / "data" / "arch_tools.json",
    )
    parser.add_argument(
        "--refresh-official",
        type=Path,
        metavar="PATH",
        help="refresh the exact seven official records into PATH before building",
    )
    parser.add_argument(
        "--verify-live",
        action="store_true",
        help="fail unless the committed official records equal a live refresh",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail on generated catalog drift without rewriting it",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _arguments(argv)
    sys.path.insert(0, str(ROOT / "src"))
    from blackforge.catalog import bundled_catalog
    from blackforge.sources import (
        OFFICIAL_ARCH_METADATA_ENDPOINT,
        V06_ARCH_ADDITIONS,
        build_arch_catalog,
        load_official_arch_metadata,
        load_official_arch_reviews,
        read_arch_catalog,
    )
    from blackforge.storage import atomic_write_json

    metadata_path = args.refresh_official or args.metadata
    if args.refresh_official is not None:
        refreshed = _refresh(V06_ARCH_ADDITIONS, OFFICIAL_ARCH_METADATA_ENDPOINT)
        atomic_write_json(metadata_path, refreshed)
        print(f"Refreshed {len(V06_ARCH_ADDITIONS)} official packages in {metadata_path}")

    reviews = load_official_arch_reviews(args.reviews)
    metadata = load_official_arch_metadata(metadata_path)
    fixture = json.loads(metadata_path.read_text(encoding="utf-8"))
    if args.verify_live:
        live = _refresh(V06_ARCH_ADDITIONS, OFFICIAL_ARCH_METADATA_ENDPOINT)
        comparable = ("endpoint", "response_sha256", "packages")
        if any(live[key] != fixture.get(key) for key in comparable):
            print("Committed official Arch metadata differs from the live endpoint", file=sys.stderr)
            return 1
        print("Committed official Arch metadata matches the live endpoint")

    existing = read_arch_catalog(args.output)
    generated = build_arch_catalog(
        existing=existing,
        reviews=reviews,
        package_metadata=metadata,
        blackarch=bundled_catalog(),
        fetched_at=str(fixture["fetched_at"]),
    )
    document = generated.to_dict()
    if args.check:
        current = json.loads(args.output.read_text(encoding="utf-8"))
        if current != document:
            print("Bundled official-Arch catalog has generator drift", file=sys.stderr)
            return 1
        print(f"Official-Arch catalog is current ({len(generated.tools)} tools)")
        return 0
    atomic_write_json(args.output, document)
    print(f"Wrote {len(generated.tools)} reviewed official-Arch tools to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

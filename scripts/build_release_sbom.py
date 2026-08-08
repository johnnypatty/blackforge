#!/usr/bin/env python3
"""Build a deterministic CycloneDX inventory for BlackForge release files."""

from __future__ import annotations

import argparse
import hashlib
import os
import uuid
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

from blackforge.storage import atomic_write_json


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _build_timestamp() -> str:
    source_epoch = os.environ.get("SOURCE_DATE_EPOCH")
    if source_epoch is None:
        return datetime.now(timezone.utc).isoformat()
    try:
        value = datetime.fromtimestamp(int(source_epoch), timezone.utc)
    except (OverflowError, ValueError) as exc:
        raise ValueError("SOURCE_DATE_EPOCH must be a valid Unix timestamp") from exc
    return value.isoformat().replace("+00:00", "Z")


def build_release_sbom(
    artifacts: Iterable[Path],
    output: Path,
    *,
    version: str,
    timestamp: str | None = None,
) -> dict[str, object]:
    paths = sorted((path.resolve() for path in artifacts), key=lambda path: path.name)
    if not paths:
        raise ValueError("At least one release artifact is required")
    if len({path.name for path in paths}) != len(paths):
        raise ValueError("Release artifact names must be unique")
    missing = [str(path) for path in paths if not path.is_file() or path.is_symlink()]
    if missing:
        raise ValueError(f"Release artifact is missing or unsafe: {missing[0]}")
    components = [
        {
            "type": "file",
            "name": path.name,
            "version": version,
            "hashes": [{"alg": "SHA-256", "content": _sha256(path)}],
            "properties": [
                {"name": "blackforge:release-asset", "value": "true"},
                {"name": "blackforge:size-bytes", "value": str(path.stat().st_size)},
            ],
        }
        for path in paths
    ]
    identity = hashlib.sha256(
        "\n".join(
            f"{component['name']}:{component['hashes'][0]['content']}"
            for component in components
        ).encode("utf-8")
    ).hexdigest()
    value: dict[str, object] = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{uuid.UUID(identity[:32])}",
        "version": 1,
        "metadata": {
            "timestamp": timestamp or _build_timestamp(),
            "component": {
                "type": "application",
                "name": "BlackForge",
                "version": version,
            },
        },
        "components": components,
    }
    atomic_write_json(output, value)
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("artifacts", nargs="+", type=Path)
    args = parser.parse_args(argv)
    build_release_sbom(args.artifacts, args.output, version=args.version)
    print(f"Wrote release SBOM: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

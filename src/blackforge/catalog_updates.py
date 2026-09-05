"""Validated, durable persistence for BlackArch catalog snapshots."""

from __future__ import annotations

from pathlib import Path

from .catalog import Catalog, CatalogError
from .catalog_reconcile import compare_catalogs, prepare_catalog_update
from .storage import StorageError, atomic_write_json_durable


def refresh_catalog(
    previous: Catalog,
    candidate: Catalog,
    destination: Path,
    *,
    dry_run: bool = False,
    approval_reason: str | None = None,
    minimum_rows: int = 2500,
) -> dict[str, object]:
    """Validate a candidate and optionally replace one catalog snapshot.

    Validation finishes before the destination is touched.  Read-only callers
    can therefore use this to inspect exactly the snapshot that would be saved
    without provisioning its parent directory.
    """

    refreshed = prepare_catalog_update(
        previous,
        candidate,
        minimum_rows=minimum_rows,
        approval_reason=approval_reason,
    )
    reconciliation = compare_catalogs(previous, candidate).to_dict()
    counts = reconciliation["counts"]
    assert isinstance(counts, dict)
    exceptional_shrink = (
        int(counts["previous"])
        and int(counts["removed"]) * 100 > int(counts["previous"]) * 2
    )
    if approval_reason is not None:
        if not isinstance(approval_reason, str) or not approval_reason.strip():
            raise CatalogError("approval_reason must be a non-empty string")
        if not exceptional_shrink:
            raise CatalogError(
                "approval_reason is only valid for an exceptional shrink above 2%"
            )
    result: dict[str, object] = {
        "path": str(destination),
        "tools": len(refreshed.tools),
        "source": refreshed.source,
        "saved": False,
        "reconciliation": reconciliation,
    }
    if refreshed.approval_reason is not None:
        result["approval_reason"] = refreshed.approval_reason
    if dry_run:
        return result
    try:
        atomic_write_json_durable(destination, refreshed.to_dict())
    except (OSError, StorageError) as exc:
        raise CatalogError(f"Unable to save catalog {destination}: {exc}") from exc
    result["saved"] = True
    return result

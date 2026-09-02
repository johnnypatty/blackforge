"""Pure BlackArch catalog comparison and guarded snapshot preparation."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .catalog import Catalog, CatalogError
from .models import Tool

_PACKAGE_NAME = re.compile(r"^[a-zA-Z0-9@._+][a-zA-Z0-9@._+-]*$")
_TOOL_FIELDS = ("name", "version", "description", "category", "website")


@dataclass(frozen=True, slots=True)
class CatalogDelta:
    """A deterministic, serializable difference between two catalog snapshots."""

    added: tuple[Tool, ...]
    removed: tuple[Tool, ...]
    changed: tuple[dict[str, object], ...]
    source: str
    fetched_at: str
    source_sha256: str
    previous_count: int
    candidate_count: int

    def to_dict(self) -> dict[str, object]:
        return {
            "source": self.source,
            "fetched_at": self.fetched_at,
            "source_sha256": self.source_sha256,
            "counts": {
                "previous": self.previous_count,
                "candidate": self.candidate_count,
                "added": len(self.added),
                "removed": len(self.removed),
                "changed": len(self.changed),
            },
            "added": [tool.to_dict() for tool in self.added],
            "removed": [tool.to_dict() for tool in self.removed],
            "changed": [dict(change) for change in self.changed],
        }


def _index_tools(catalog: Catalog) -> dict[str, Tool]:
    return {tool.name.casefold(): tool for tool in catalog.tools}


def compare_catalogs(previous: Catalog, candidate: Catalog) -> CatalogDelta:
    """Compare complete catalog records without changing either snapshot."""

    previous_index = _index_tools(previous)
    candidate_index = _index_tools(candidate)
    added = tuple(
        candidate_index[identity]
        for identity in sorted(candidate_index.keys() - previous_index.keys())
    )
    removed = tuple(
        previous_index[identity]
        for identity in sorted(previous_index.keys() - candidate_index.keys())
    )
    changed: list[dict[str, object]] = []
    for identity in sorted(previous_index.keys() & candidate_index.keys()):
        before = previous_index[identity]
        after = candidate_index[identity]
        fields = {
            field: {"before": getattr(before, field), "after": getattr(after, field)}
            for field in _TOOL_FIELDS
            if getattr(before, field) != getattr(after, field)
        }
        if fields:
            changed.append({"name": after.name, "fields": fields})
    return CatalogDelta(
        added=added,
        removed=removed,
        changed=tuple(changed),
        source=candidate.source,
        fetched_at=candidate.fetched_at,
        source_sha256=candidate.source_sha256,
        previous_count=len(previous.tools),
        candidate_count=len(candidate.tools),
    )


def _validate_catalog(catalog: Catalog) -> None:
    names: set[str] = set()
    for tool in catalog.tools:
        if not isinstance(tool.name, str) or not _PACKAGE_NAME.fullmatch(tool.name):
            raise CatalogError(f"Unsafe or invalid package name: {tool.name!r}")
        identity = tool.name.casefold()
        if identity in names:
            raise CatalogError("Catalog contains duplicate package names")
        names.add(identity)
    # Serializing validates the additive history and approval fields even if a
    # caller directly modified a Catalog after it was constructed.
    catalog.to_dict()


def _validated_minimum_rows(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise CatalogError("minimum_rows must be a positive integer")
    return value


def _copy_history(history: list[dict[str, object]]) -> list[dict[str, object]]:
    return [
        {
            **event,
            "tool": dict(event["tool"]),
        }
        for event in history
    ]


def prepare_catalog_update(
    previous: Catalog,
    candidate: Catalog,
    *,
    minimum_rows: int = 2500,
    approval_reason: str | None = None,
) -> Catalog:
    """Return a checked replacement snapshot with retirement history retained."""

    minimum = _validated_minimum_rows(minimum_rows)
    _validate_catalog(previous)
    _validate_catalog(candidate)
    if len(candidate.tools) < minimum:
        raise CatalogError(
            f"Only {len(candidate.tools)} rows were parsed; refusing to replace the catalog"
        )

    delta = compare_catalogs(previous, candidate)
    approved = isinstance(approval_reason, str) and approval_reason.strip()
    if (
        len(previous.tools)
        and len(delta.removed) * 100 > len(previous.tools) * 2
        and not approved
    ):
        raise CatalogError(
            "Catalog removes more than 2% of active tools; provide a nonblank "
            "approval_reason after reviewing the upstream change"
        )

    history = _copy_history(previous.retirement_history)
    candidate_names = {tool.name.casefold() for tool in candidate.tools}
    returned_names: set[str] = set()
    for event in reversed(history):
        identity = str(event["name"]).casefold()
        if (
            identity in candidate_names
            and identity not in returned_names
            and event["returned_at"] is None
        ):
            event["returned_at"] = candidate.fetched_at
            returned_names.add(identity)

    for tool in delta.removed:
        history.append(
            {
                "source": "blackarch",
                "name": tool.name,
                "tool": tool.to_dict(),
                "last_seen_at": previous.fetched_at,
                "retired_at": candidate.fetched_at,
                "returned_at": None,
            }
        )

    return Catalog(
        tools=list(candidate.tools),
        source=candidate.source,
        fetched_at=candidate.fetched_at,
        source_sha256=candidate.source_sha256,
        retirement_history=history,
        approval_reason=approval_reason.strip() if approved else None,
    )

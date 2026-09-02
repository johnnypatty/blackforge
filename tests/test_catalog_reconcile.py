from __future__ import annotations

import pytest

from blackforge.catalog import Catalog, CatalogError
from blackforge.catalog_reconcile import compare_catalogs, prepare_catalog_update
from blackforge.models import Tool


def _catalog(*tools: Tool, fetched_at: str = "2026-09-02T12:00:00+00:00") -> Catalog:
    return Catalog(
        tools=list(tools),
        source="https://www.blackarch.org/tools.html",
        fetched_at=fetched_at,
        source_sha256="a" * 64,
    )


def _tool(
    name: str,
    version: str = "1",
    description: str = "description",
    category: str = "blackarch-misc",
    website: str = "https://example.test/tool",
) -> Tool:
    return Tool(name, version, description, category, website)


def test_catalog_delta_is_complete_deterministic_and_ignores_fetch_time() -> None:
    previous = _catalog(
        _tool("beta"),
        _tool("alpha", version="1"),
        _tool("retired"),
        fetched_at="2026-09-01T12:00:00+00:00",
    )
    candidate = _catalog(
        _tool("zeta"),
        _tool("alpha", version="2"),
        _tool("beta"),
        fetched_at="2026-09-02T12:00:00+00:00",
    )

    delta = compare_catalogs(previous, candidate)

    assert delta.to_dict() == {
        "source": "https://www.blackarch.org/tools.html",
        "fetched_at": "2026-09-02T12:00:00+00:00",
        "source_sha256": "a" * 64,
        "counts": {"previous": 3, "candidate": 3, "added": 1, "removed": 1, "changed": 1},
        "added": [_tool("zeta").to_dict()],
        "removed": [_tool("retired").to_dict()],
        "changed": [
            {"name": "alpha", "fields": {"version": {"before": "1", "after": "2"}}}
        ],
    }
    assert previous.tools[0].name == "alpha"
    assert candidate.tools[0].name == "alpha"


def test_catalog_delta_detects_all_tool_fields_using_casefold_identity() -> None:
    previous = _catalog(_tool("Alpha", "1", "old", "blackarch-old", "https://old.test"))
    candidate = _catalog(_tool("alpha", "2", "new", "blackarch-new", "https://new.test"))

    assert compare_catalogs(previous, candidate).to_dict()["changed"] == [
        {
            "name": "alpha",
            "fields": {
                "name": {"before": "Alpha", "after": "alpha"},
                "version": {"before": "1", "after": "2"},
                "description": {"before": "old", "after": "new"},
                "category": {"before": "blackarch-old", "after": "blackarch-new"},
                "website": {"before": "https://old.test", "after": "https://new.test"},
            },
        }
    ]


def test_catalog_delta_ignores_shuffled_unchanged_rows_and_fetch_time() -> None:
    previous = _catalog(
        _tool("beta"), _tool("alpha"), fetched_at="2026-09-01T00:00:00+00:00"
    )
    candidate = _catalog(
        _tool("alpha"), _tool("beta"), fetched_at="2026-09-02T00:00:00+00:00"
    )

    assert compare_catalogs(previous, candidate).to_dict()["counts"] == {
        "previous": 2,
        "candidate": 2,
        "added": 0,
        "removed": 0,
        "changed": 0,
    }


def test_prepare_update_persists_retirement_and_return_history() -> None:
    original = _catalog(_tool("alpha"), _tool("beta"), fetched_at="2026-09-01T00:00:00+00:00")
    retired = _catalog(_tool("beta"), fetched_at="2026-09-02T00:00:00+00:00")

    after_retirement = prepare_catalog_update(
        original, retired, minimum_rows=1, approval_reason="upstream removal reviewed"
    )
    assert after_retirement.retirement_history == [
        {
            "source": "blackarch",
            "name": "alpha",
            "tool": _tool("alpha").to_dict(),
            "last_seen_at": "2026-09-01T00:00:00+00:00",
            "retired_at": "2026-09-02T00:00:00+00:00",
            "returned_at": None,
        }
    ]
    assert after_retirement.approval_reason == "upstream removal reviewed"
    assert "alpha" not in after_retirement.by_name
    assert after_retirement.search("alpha") == []

    returned = prepare_catalog_update(
        after_retirement,
        _catalog(_tool("alpha", version="2"), _tool("beta"), fetched_at="2026-09-03T00:00:00+00:00"),
        minimum_rows=1,
    )
    assert returned.retirement_history[0]["returned_at"] == "2026-09-03T00:00:00+00:00"

    retired_again = prepare_catalog_update(
        returned,
        _catalog(_tool("beta"), fetched_at="2026-09-04T00:00:00+00:00"),
        minimum_rows=1,
        approval_reason="later upstream removal reviewed",
    )
    assert len(retired_again.retirement_history) == 2
    assert retired_again.retirement_history[0]["returned_at"] == "2026-09-03T00:00:00+00:00"
    assert retired_again.retirement_history[1]["returned_at"] is None


@pytest.mark.parametrize("minimum_rows", [-1, 0, True, "1"])
def test_prepare_update_rejects_invalid_minimum_rows(minimum_rows: object) -> None:
    catalog = _catalog(_tool("alpha"))
    with pytest.raises(CatalogError, match="minimum_rows"):
        prepare_catalog_update(catalog, catalog, minimum_rows=minimum_rows)  # type: ignore[arg-type]


def test_prepare_update_rejects_too_few_candidate_rows_and_unsafe_names() -> None:
    previous = _catalog(_tool("alpha"), _tool("beta"))
    with pytest.raises(CatalogError, match="Only 1 rows"):
        prepare_catalog_update(previous, _catalog(_tool("alpha")), minimum_rows=2)

    unsafe = _catalog(_tool("alpha"))
    unsafe.tools[0] = _tool("alpha;id")
    with pytest.raises(CatalogError, match="Unsafe"):
        prepare_catalog_update(unsafe, unsafe, minimum_rows=1)


def test_prepare_update_rejects_duplicate_mutated_catalogs() -> None:
    catalog = _catalog(_tool("alpha"), _tool("beta"))
    catalog.tools.append(_tool("ALPHA"))
    with pytest.raises(CatalogError, match="duplicate"):
        prepare_catalog_update(catalog, catalog, minimum_rows=1)


def test_prepare_update_limits_removals_to_two_percent_without_approval() -> None:
    previous = _catalog(*[_tool(f"tool-{index}") for index in range(50)])
    exactly_two_percent = _catalog(*[_tool(f"tool-{index}") for index in range(49)])
    prepare_catalog_update(previous, exactly_two_percent, minimum_rows=1)

    more_than_two_percent = _catalog(*[_tool(f"tool-{index}") for index in range(48)])
    with pytest.raises(CatalogError, match="2%"):
        prepare_catalog_update(previous, more_than_two_percent, minimum_rows=1)
    approved = prepare_catalog_update(
        previous,
        more_than_two_percent,
        minimum_rows=1,
        approval_reason="reviewed upstream retirement",
    )
    assert approved.approval_reason == "reviewed upstream retirement"


def test_prepare_update_rejects_malformed_history_even_with_approval() -> None:
    previous = _catalog(_tool("alpha"), _tool("beta"))
    previous.retirement_history = [{"source": "blackarch"}]
    with pytest.raises(CatalogError, match="retirement history"):
        prepare_catalog_update(
            previous,
            _catalog(_tool("beta")),
            minimum_rows=1,
            approval_reason="reviewed",
        )


def test_prepare_update_marks_only_latest_unreturned_retirement_as_returned() -> None:
    previous = _catalog(_tool("beta"), fetched_at="2026-09-03T00:00:00+00:00")
    previous.retirement_history = [
        {
            "source": "blackarch",
            "name": "alpha",
            "tool": _tool("alpha", version="1").to_dict(),
            "last_seen_at": "2026-09-01T00:00:00+00:00",
            "retired_at": "2026-09-02T00:00:00+00:00",
            "returned_at": None,
        },
        {
            "source": "blackarch",
            "name": "alpha",
            "tool": _tool("alpha", version="2").to_dict(),
            "last_seen_at": "2026-09-02T00:00:00+00:00",
            "retired_at": "2026-09-03T00:00:00+00:00",
            "returned_at": None,
        },
    ]

    updated = prepare_catalog_update(
        previous,
        _catalog(_tool("alpha"), _tool("beta"), fetched_at="2026-09-04T00:00:00+00:00"),
        minimum_rows=1,
    )

    assert [event["returned_at"] for event in updated.retirement_history] == [
        None,
        "2026-09-04T00:00:00+00:00",
    ]

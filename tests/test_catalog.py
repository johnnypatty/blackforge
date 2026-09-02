from __future__ import annotations

from pathlib import Path

import pytest

from blackforge.catalog import Catalog, CatalogError, parse_catalog_html
from blackforge.models import Tool


def test_realistic_parser() -> None:
    data = (Path(__file__).parent / "fixtures" / "tools.html").read_bytes()
    catalog = parse_catalog_html(data, minimum_rows=1)
    assert [tool.name for tool in catalog.tools] == ["alpha-tool", "beta-tool"]
    assert catalog.tools[0].description == "An alpha & beta analyzer."
    assert catalog.tools[0].category == "blackarch-scanner"
    assert catalog.tools[0].website == "https://example.test/alpha"


def test_parser_rejects_truncated_table_before_replacing_catalog() -> None:
    data = b"""
    <table><tbody><tr>
    <td class=tbl-name>alpha</td>
    <td class=tbl-version>1</td>
    <td class=tbl-description>description</td>
    <td class=tbl-categorie>blackarch-misc</td>
    <td class=tbl-homepage><a href=https://example.test>site</a></td>
    """
    with pytest.raises(CatalogError, match="incomplete"):
        parse_catalog_html(data, minimum_rows=1)


def test_parser_preserves_malformed_column_recovery() -> None:
    data = b"""
    <table><tbody><tr>
    <td class=tbl-name>alpha</td>
    <td class=tbl-version>1</td>
    <td class=tbl-description>description</td>
    <td class=tbl-categorie>wrong-column</td>
    <td class=tbl-homepage><a href="tail|blackarch-misc|https://example.test">site</a></td>
    </tr></tbody></table>
    """
    catalog = parse_catalog_html(data, minimum_rows=1)
    assert catalog.tools[0] == Tool(
        "alpha", "1", "description tail", "blackarch-misc", "https://example.test"
    )
def test_search_ranks_exact_name_first() -> None:
    catalog = Catalog(
        tools=[
            Tool("nmap", "1", "network mapper", "blackarch-scanner"),
            Tool("nmap-helper", "1", "helper", "blackarch-misc"),
            Tool("other", "1", "mentions nmap", "blackarch-misc"),
        ],
        source="test",
        fetched_at="now",
    )
    assert [tool.name for tool in catalog.search("nmap")] == [
        "nmap",
        "nmap-helper",
        "other",
    ]


def test_catalog_rejects_duplicate_names() -> None:
    with pytest.raises(CatalogError, match="duplicate"):
        Catalog(
            tools=[
                Tool("same", "1", "", "blackarch-misc"),
                Tool("same", "2", "", "blackarch-misc"),
            ],
            source="test",
            fetched_at="now",
        )


def test_catalog_rejects_case_insensitive_duplicate_names() -> None:
    with pytest.raises(CatalogError, match="duplicate"):
        Catalog(
            tools=[
                Tool("Same", "1", "", "blackarch-misc"),
                Tool("same", "2", "", "blackarch-misc"),
            ],
            source="test",
            fetched_at="now",
        )


def test_catalog_rejects_malformed_tool_rows() -> None:
    with pytest.raises(CatalogError, match="index 0"):
        Catalog.from_dict(
            {
                "schema_version": 1,
                "tools": ["not-an-object"],
            }
        )


def test_catalog_round_trips_retirement_history_and_approval_reason() -> None:
    catalog = Catalog(
        tools=[Tool("beta", "1", "", "blackarch-misc")],
        source="test",
        fetched_at="2026-09-02T00:00:00+00:00",
        retirement_history=[
            {
                "source": "blackarch",
                "name": "alpha",
                "tool": Tool("alpha", "1", "", "blackarch-misc").to_dict(),
                "last_seen_at": "2026-09-01T00:00:00+00:00",
                "retired_at": "2026-09-02T00:00:00+00:00",
                "returned_at": None,
            }
        ],
        approval_reason="reviewed upstream removal",
    )

    assert Catalog.from_dict(catalog.to_dict()).to_dict() == catalog.to_dict()


def test_catalog_rejects_present_malformed_retirement_history() -> None:
    with pytest.raises(CatalogError, match="retirement history"):
        Catalog.from_dict(
            {
                "schema_version": 1,
                "tools": [],
                "retirement_history": [{"source": "blackarch"}],
            }
        )


def test_bundled_catalog_is_large_and_consistent() -> None:
    from blackforge.catalog import bundled_catalog

    catalog = bundled_catalog()
    assert len(catalog.tools) >= 2500
    assert "blackarch-webapp" in catalog.categories
    assert all(tool.name and tool.category for tool in catalog.tools)

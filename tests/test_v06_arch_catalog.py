from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from blackforge.catalog import bundled_catalog
from blackforge.sources import (
    SourceError,
    build_arch_catalog,
    bundled_arch_catalog,
    load_official_arch_metadata,
    load_official_arch_reviews,
    resolve_arch_tool,
    validate_arch_additions,
)

V05_ARCH_TOOLS = (
    "aircrack-ng",
    "arch-audit",
    "hashcat",
    "john",
    "masscan",
    "nmap",
    "sqlmap",
    "tcpdump",
    "wireshark-cli",
    "wireshark-qt",
)
V06_ARCH_ADDITIONS = (
    "apparmor",
    "audit",
    "cargo-audit",
    "clamav",
    "gitleaks",
    "lynis",
    "trivy",
)
EXPECTED_V06_ARCH_TOOLS = tuple(sorted((*V05_ARCH_TOOLS, *V06_ARCH_ADDITIONS)))
EXPECTED_COMMANDS = {
    "apparmor": ("aa-status", "aa-enforce", "aa-complain", "apparmor_parser"),
    "audit": ("auditctl", "ausearch", "aureport", "auditd"),
    "cargo-audit": ("cargo-audit",),
    "clamav": ("clamscan", "clamdscan", "freshclam", "sigtool"),
    "gitleaks": ("gitleaks",),
    "lynis": ("lynis",),
    "trivy": ("trivy",),
}
EXPECTED_REPOSITORIES = {
    "apparmor": "extra",
    "audit": "core",
    "cargo-audit": "extra",
    "clamav": "extra",
    "gitleaks": "extra",
    "lynis": "extra",
    "trivy": "extra",
}
ROOT = Path(__file__).resolve().parents[1]
REVIEWS = ROOT / "catalog" / "official_arch_reviews.json"
METADATA = ROOT / "tests" / "fixtures" / "arch_packages_v06.json"


def test_v06_arch_catalog_is_exact_additive_tranche() -> None:
    catalog = bundled_arch_catalog()
    names = tuple(tool.name for tool in catalog.tools)
    assert names == EXPECTED_V06_ARCH_TOOLS
    assert len(names) == 17
    assert set(names) - set(V05_ARCH_TOOLS) == set(V06_ARCH_ADDITIONS)
    additions = tuple(
        tool for tool in catalog.tools if tool.name in V06_ARCH_ADDITIONS
    )
    validate_arch_additions(additions, blackarch=bundled_catalog())


def test_v06_review_file_contains_exactly_the_approved_seven() -> None:
    reviews = load_official_arch_reviews(REVIEWS)
    assert tuple(reviews) == V06_ARCH_ADDITIONS
    assert {name: seed.commands for name, seed in reviews.items()} == EXPECTED_COMMANDS


def test_metadata_fixture_is_bound_to_normalized_official_response() -> None:
    document = json.loads(METADATA.read_text(encoding="utf-8"))
    assert document["endpoint"] == "https://archlinux.org/packages/search/json/"
    assert len(document["response_sha256"]) == 64
    metadata = load_official_arch_metadata(METADATA)
    assert tuple(metadata) == V06_ARCH_ADDITIONS
    assert all(item["repo"] in {"core", "extra", "multilib"} for item in metadata.values())


def test_generator_is_idempotent_from_the_committed_seventeen() -> None:
    existing = bundled_arch_catalog()
    generated = build_arch_catalog(
        existing=existing,
        reviews=load_official_arch_reviews(REVIEWS),
        package_metadata=load_official_arch_metadata(METADATA),
        blackarch=bundled_catalog(),
        fetched_at=existing.fetched_at,
    )
    assert generated == existing


def test_generator_rejects_unreviewed_baseline_changes() -> None:
    existing = bundled_arch_catalog()
    with pytest.raises(SourceError, match="exact v0.5 ten"):
        build_arch_catalog(
            existing=type(existing)(
                tools=existing.tools[1:],
                source=existing.source,
                fetched_at=existing.fetched_at,
                label=existing.label,
            ),
            reviews=load_official_arch_reviews(REVIEWS),
            package_metadata=load_official_arch_metadata(METADATA),
            blackarch=bundled_catalog(),
            fetched_at=existing.fetched_at,
        )


def test_browsing_new_entries_never_executes_a_documented_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        raise AssertionError("catalog browsing must not start a process")

    monkeypatch.setattr(subprocess, "run", fail)
    monkeypatch.setattr(subprocess, "Popen", fail)
    for name in V06_ARCH_ADDITIONS:
        tool = resolve_arch_tool(name)
        assert tool.package_target == f"{EXPECTED_REPOSITORIES[name]}/{name}"
        assert tool.commands == EXPECTED_COMMANDS[name]

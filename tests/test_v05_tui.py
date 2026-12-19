from __future__ import annotations

import pytest

from blackforge.backend import PacmanBackend
from blackforge.catalog import bundled_catalog
from blackforge.commands import (
    install_center_support as install_center_support_commands,
)
from blackforge.models import Tool
from blackforge.sources import resolve_arch_tool
from blackforge.tui import TuiError, TuiMetadata, TuiState


def _state() -> TuiState:
    amass = Tool("amass", "4.2.0", "subdomain scanner", "blackarch-scanner")
    nmap = resolve_arch_tool("arch:extra/nmap")
    return TuiState(
        [amass, nmap],
        metadata={
            "amass": TuiMetadata(
                "blackarch", False, True, "recently-maintained", "current"
            ),
            "arch:extra/nmap": TuiMetadata(
                "arch", True, None, "unknown", "unknown"
            ),
        },
    )


def test_tui_filters_compose_and_preserve_unknown() -> None:
    state = _state()
    state.set_filter("source", "arch")
    state.set_filter("installed", "yes")
    assert [tool.name for tool in state.visible] == ["nmap"]
    assert state.metadata["arch:extra/nmap"].available is None


def test_tui_unknown_filter_is_explicit() -> None:
    state = _state()
    state.set_filter("available", "unknown")
    assert [tool.name for tool in state.visible] == ["nmap"]
    state.set_filter("available", "all")
    assert len(state.visible) == 2


def test_tui_selection_summary_distinguishes_pending_installs() -> None:
    state = _state()
    state.selected = {"amass", "arch:extra/nmap"}
    assert state.selection_summary() == {
        "selected": ["amass", "arch:extra/nmap"],
        "selected_count": 2,
        "installed_count": 1,
        "pending_install_count": 1,
        "unknown_install_count": 0,
    }


def test_tui_rejects_unknown_filter_name_and_value() -> None:
    state = _state()
    with pytest.raises(TuiError, match="filter"):
        state.set_filter("owner", "me")
    with pytest.raises(TuiError, match="value"):
        state.set_filter("installed", "maybe")


def test_cli_builds_honest_tui_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = PacmanBackend()
    monkeypatch.setattr(PacmanBackend, "supported", property(lambda _self: True))
    monkeypatch.setattr(PacmanBackend, "repo_enabled", property(lambda _self: True))
    monkeypatch.setattr(backend, "installed_packages", lambda: {"amass": "4.2.0"})
    monkeypatch.setattr(
        backend,
        "available_packages",
        lambda: {"amass": "4.2.0", "nmap": "7.97"},
    )
    amass = bundled_catalog().by_name["amass"]
    nmap = resolve_arch_tool("arch:extra/nmap")
    metadata = install_center_support_commands._build_tui_metadata([amass, nmap], backend)
    assert metadata["amass"].installed is True
    assert metadata["amass"].available is True
    assert metadata["arch:extra/nmap"].installed is False
    assert metadata["arch:extra/nmap"].source == "arch"
    assert metadata["arch:extra/nmap"].maintenance_group == "unknown"
    assert metadata["arch:extra/nmap"].maintenance_status == "unknown"
    assert metadata["arch:extra/nmap"].maintenance_freshness == "unknown"
    assert metadata["arch:extra/nmap"].maintenance_checked_at is None

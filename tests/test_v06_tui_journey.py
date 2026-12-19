from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from blackforge import cli, tui
from blackforge.commands import tui as tui_commands
from blackforge.install_center import (
    InstallCandidate,
    InstallCenterResult,
    InstallCenterStage,
    InstallCenterState,
    ReadinessItem,
    ReadinessReport,
)
from blackforge.sources import InstallSource, SourceQualifiedReference
from blackforge.tui import TuiError, filter_options, run_install_center

ENTER = 10
SPACE = ord(" ")


class FakeScreen:
    def __init__(self, keys, *, height: int = 24, width: int = 100):
        self.keys = iter(keys)
        self.height = height
        self.width = width
        self.lines: list[str] = []

    def getmaxyx(self):
        return self.height, self.width

    def keypad(self, _enabled):
        return None

    def erase(self):
        self.lines = []

    def refresh(self):
        return None

    def getch(self):
        return next(self.keys)

    def addnstr(self, _row, _column, value, _limit, *_attributes):
        self.lines.append(str(value))


class ClippingScreen(FakeScreen):
    def addnstr(self, _row, _column, value, limit, *_attributes):
        self.lines.append(str(value)[:limit])


def _candidate() -> InstallCandidate:
    reference = SourceQualifiedReference(
        InstallSource.OFFICIAL_ARCH, "extra", "nmap"
    )
    return InstallCandidate(
        identity=reference.identity,
        install_ref=reference,
        name="nmap",
        source="official-arch",
        repository="extra",
        description="Network exploration tool",
        categories=("scanner", "network"),
        commands=("nmap",),
        version="7.99-3",
        download_size_bytes=1_000,
        installed_size_bytes=2_000,
        installed=False,
        available=True,
        maintenance_group="current",
        maintenance_status="current",
        file_evidence="signed package file list",
        runtime_evidence="not executed",
        health_summary="Available and reviewed; runtime not tested",
        installable=True,
    )


class FakeController:
    def __init__(self):
        ready = ReadinessItem("ready", "ready", "Ready")
        self.report = ReadinessReport(
            ready, ready, ready, ready, ready, ready, ()
        )
        self.candidate = _candidate()
        self.state = InstallCenterState()
        self.services = SimpleNamespace(executed=[])

    def start(self):
        self.state = replace(self.state, readiness=self.report)
        return self.state

    def continue_to_discovery(self):
        return self.search("")

    def search(self, query):
        candidates = (self.candidate,) if query.casefold() in "nmap" else ()
        self.state = replace(
            self.state,
            stage=InstallCenterStage.DISCOVER,
            query=query,
            candidates=candidates,
            cursor=0,
        )
        return self.state

    def move(self, _delta):
        return self.state

    def toggle(self, identity):
        self.state = replace(
            self.state,
            cart=self.state.cart.toggled(self.candidate.install_ref),
        )
        return self.state

    def inspect(self, identity):
        self.state = replace(
            self.state,
            stage=InstallCenterStage.INSPECT,
            selected_reference=identity,
        )
        return self.state

    def review(self, _options):
        self.state = replace(
            self.state,
            stage=InstallCenterStage.REVIEW,
            plan=SimpleNamespace(
                requested=self.state.cart.references,
                packages=(),
                requested_targets=("extra/nmap",),
                apply_argv=("pacman", "-S", "extra/nmap"),
                digest="a" * 64,
                snapshot=SimpleNamespace(policy="off", ready=False),
                warnings=(),
            ),
        )
        return self.state

    def install(self, _options, confirmer):
        if not confirmer("Install reviewed plan?"):
            return self.state
        self.services.executed.append(("install", self.state.cart.references))
        self.state = replace(
            self.state,
            stage=InstallCenterStage.RESULT,
            result=InstallCenterResult("install", "completed"),
        )
        return self.state

    def cancel(self):
        self.state = replace(
            self.state,
            stage=InstallCenterStage.RESULT,
            result=InstallCenterResult("cancelled", "Cancelled"),
        )
        return self.state


def test_tui_search_select_review_and_install_without_copying_command():
    keys = [ENTER, ord("/"), *map(ord, "nmap"), ENTER, SPACE, ord("r"), ord("i"), ord("y")]
    screen = FakeScreen(keys)
    controller = FakeController()

    final = run_install_center(
        controller,
        screen_factory=lambda draw: draw(screen),
    )

    assert final.stage is InstallCenterStage.RESULT
    assert controller.services.executed == [
        ("install", ("arch:extra/nmap",))
    ]


def test_dynamic_category_filter_options_are_sorted():
    assert filter_options("category", [_candidate()]) == (
        "all",
        "network",
        "scanner",
    )


def test_tui_discovery_pairs_historical_status_with_expired_observation():
    candidate = replace(
        _candidate(),
        maintenance_status="current",
        maintenance_freshness="expired",
        maintenance_checked_at="2026-07-01",
    )
    state = InstallCenterState(
        stage=InstallCenterStage.DISCOVER,
        candidates=(candidate,),
    )
    screen = ClippingScreen([], width=80)

    tui._draw_discovery(screen, state)

    assert any(
        "maintenance=current/expired" in line
        and "checked=2026-07-01" in line
        for line in screen.lines
    )


def test_tui_details_pair_unknown_status_with_unknown_observation():
    candidate = replace(
        _candidate(),
        maintenance_status="unknown",
        maintenance_freshness="unknown",
        maintenance_checked_at=None,
    )
    state = InstallCenterState(
        stage=InstallCenterStage.INSPECT,
        candidates=(candidate,),
        selected_reference=candidate.identity,
    )
    screen = FakeScreen([])

    tui._draw_inspect(screen, state)

    assert "Maintenance: unknown / unknown (checked unknown)" in screen.lines


def test_narrow_terminal_fallback_is_actionable_and_nonmutating():
    controller = FakeController()
    screen = FakeScreen([], height=23, width=79)

    with pytest.raises(TuiError, match="blackforge search"):
        run_install_center(controller, screen_factory=lambda draw: draw(screen))

    assert controller.services.executed == []


def test_cli_tui_routes_to_the_goal_complete_install_center(monkeypatch):
    controller = FakeController()
    launched: list[object] = []

    class Backend:
        def __init__(self, **_kwargs):
            pass

        def configure_reference_resolver(self, _resolver):
            return None

    monkeypatch.setattr(cli, "PacmanBackend", Backend)
    monkeypatch.setattr(
        tui_commands,
        "_build_install_center_controller",
        lambda _catalog, _backend: controller,
        raising=False,
    )
    monkeypatch.setattr(
        tui_commands,
        "run_install_center",
        lambda value: launched.append(value) or value.state,
        raising=False,
    )

    assert cli.run(["tui"]) == 0
    assert launched == [controller]

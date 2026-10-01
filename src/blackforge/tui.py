from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TypeAlias

from .install_center import (
    InstallCandidate,
    InstallCenterController,
    InstallCenterError,
    InstallCenterStage,
    InstallCenterState,
)
from .models import Tool
from .operations import OperationOptions
from .sources import ArchTool


class TuiError(RuntimeError):
    pass


TuiTool: TypeAlias = Tool | ArchTool


@dataclass(frozen=True, slots=True)
class TuiMetadata:
    source: str
    installed: bool | None
    available: bool | None
    maintenance_group: str
    maintenance_status: str
    maintenance_freshness: str = "unknown"
    maintenance_checked_at: str | None = None


@dataclass(slots=True)
class TuiFilters:
    source: str | None = None
    installed: str | None = None
    available: str | None = None
    maintenance_group: str | None = None
    maintenance_status: str | None = None

    def active(self) -> dict[str, str]:
        return {
            name: value
            for name, value in (
                ("source", self.source),
                ("installed", self.installed),
                ("available", self.available),
                ("maintenance_group", self.maintenance_group),
                ("maintenance_status", self.maintenance_status),
            )
            if value is not None
        }


def _category(tool: TuiTool) -> str:
    if isinstance(tool, ArchTool):
        return ", ".join(tool.categories)
    return tool.category


def _reference(tool: TuiTool) -> str:
    if isinstance(tool, ArchTool):
        return tool.id
    return tool.name


@dataclass(slots=True)
class TuiState:
    tools: list[TuiTool]
    metadata: dict[str, TuiMetadata] = field(default_factory=dict)
    filters: TuiFilters = field(default_factory=TuiFilters)
    query: str = ""
    cursor: int = 0
    selected: set[str] = field(default_factory=set)

    @property
    def visible(self) -> list[TuiTool]:
        terms = self.query.casefold().split()
        return [
            tool
            for tool in self.tools
            if (not terms or all(
                term in f"{tool.name} {tool.description} {_category(tool)}".casefold()
                for term in terms
            ))
            and self._matches_filters(tool)
        ]

    def _matches_filters(self, tool: TuiTool) -> bool:
        metadata = self.metadata.get(
            _reference(tool),
            TuiMetadata("unknown", None, None, "unknown", "unknown"),
        )
        if self.filters.source and metadata.source != self.filters.source:
            return False
        if self.filters.installed and not _matches_bool(
            metadata.installed, self.filters.installed
        ):
            return False
        if self.filters.available and not _matches_bool(
            metadata.available, self.filters.available
        ):
            return False
        if (
            self.filters.maintenance_group
            and metadata.maintenance_group != self.filters.maintenance_group
        ):
            return False
        return not (
            self.filters.maintenance_status
            and metadata.maintenance_status != self.filters.maintenance_status
        )

    def move(self, amount: int) -> None:
        visible = self.visible
        if not visible:
            self.cursor = 0
            return
        self.cursor = min(max(0, self.cursor + amount), len(visible) - 1)

    def set_query(self, query: str) -> None:
        self.query = query.strip()
        self.cursor = 0

    def set_filter(self, name: str, value: str) -> None:
        allowed: dict[str, set[str]] = {
            "source": {"arch", "blackarch", "unknown"},
            "installed": {"yes", "no", "unknown"},
            "available": {"yes", "no", "unknown"},
            "maintenance_group": {
                "current",
                "recently-maintained",
                "needs-attention",
                "unknown",
            },
            "maintenance_status": {"current", "stale", "archived", "unknown"},
        }
        if name not in allowed:
            raise TuiError(f"Unknown TUI filter: {name}")
        normalized = value.strip().casefold()
        if normalized == "all":
            setattr(self.filters, name, None)
        elif normalized not in allowed[name]:
            raise TuiError(f"Invalid value for TUI filter {name}: {value}")
        else:
            setattr(self.filters, name, normalized)
        self.cursor = 0

    def selection_summary(self) -> dict[str, object]:
        selected = sorted(self.selected)
        installed = 0
        pending = 0
        unknown = 0
        for reference in selected:
            value = self.metadata.get(reference)
            if value is None or value.installed is None:
                unknown += 1
            elif value.installed:
                installed += 1
            else:
                pending += 1
        return {
            "selected": selected,
            "selected_count": len(selected),
            "installed_count": installed,
            "pending_install_count": pending,
            "unknown_install_count": unknown,
        }

    def toggle(self) -> None:
        visible = self.visible
        if not visible:
            return
        reference = _reference(visible[self.cursor])
        if reference in self.selected:
            self.selected.remove(reference)
        else:
            self.selected.add(reference)


def _matches_bool(value: bool | None, expected: str) -> bool:
    return ("unknown" if value is None else "yes" if value else "no") == expected


def run_tui(
    tools: Iterable[TuiTool],
    *,
    metadata: dict[str, TuiMetadata] | None = None,
) -> list[str]:
    try:
        import curses
    except ImportError as exc:
        raise TuiError(
            "The full-screen interface requires Python curses on Linux"
        ) from exc
    state = TuiState(list(tools), metadata=metadata or {})

    def application(screen) -> list[str] | None:
        curses.curs_set(0)
        screen.keypad(True)
        while True:
            _draw(screen, state)
            key = screen.getch()
            if key in {ord("q"), 27}:
                return None
            if key in {curses.KEY_UP, ord("k")}:
                state.move(-1)
            elif key in {curses.KEY_DOWN, ord("j")}:
                state.move(1)
            elif key == curses.KEY_PPAGE:
                state.move(-10)
            elif key == curses.KEY_NPAGE:
                state.move(10)
            elif key == ord(" "):
                state.toggle()
            elif key == ord("/"):
                state.set_query(_prompt(screen, "Search: "))
            elif key == ord("f"):
                value = _prompt(screen, "Filter field=value (all clears): ").strip()
                if "=" in value:
                    name, selected = value.split("=", 1)
                    try:
                        state.set_filter(name.strip(), selected.strip())
                    except TuiError:
                        pass
            elif key == ord("r"):
                _selection_review(screen, state)
            elif key in {10, 13, curses.KEY_ENTER}:
                if state.selected:
                    return sorted(state.selected)
                visible = state.visible
                return [visible[state.cursor].name] if visible else []
            elif key == ord("i"):
                visible = state.visible
                if visible:
                    _details(screen, visible[state.cursor])
        return None

    try:
        result = curses.wrapper(application)
    except curses.error as exc:
        raise TuiError(
            "Unable to open the full-screen interface; use `blackforge interactive` instead"
        ) from exc
    return result or []


def _draw(screen, state: TuiState) -> None:
    screen.erase()
    height, width = screen.getmaxyx()
    title = (
        f" BlackForge | {len(state.visible)} tools | "
        f"{len(state.selected)} selected | / search  f filter  r review  "
        "space select  i info  enter continue  q quit "
    )
    screen.addnstr(0, 0, title, max(1, width - 1))
    if state.query:
        screen.addnstr(1, 0, f"Filter: {state.query}", max(1, width - 1))
    elif state.filters.active():
        active = ", ".join(
            f"{name}={value}" for name, value in state.filters.active().items()
        )
        screen.addnstr(1, 0, f"Filters: {active}", max(1, width - 1))
    visible = state.visible
    page_height = max(1, height - 3)
    start = max(0, min(state.cursor - page_height + 1, len(visible) - page_height))
    for row, tool in enumerate(visible[start : start + page_height], start=2):
        index = start + row - 2
        marker = "[x]" if _reference(tool) in state.selected else "[ ]"
        line = f"{marker} {tool.name:<28} {_category(tool):<24} {tool.description}"
        attributes = 0
        if index == state.cursor:
            attributes = __import__("curses").A_REVERSE
        screen.addnstr(row, 0, line, max(1, width - 1), attributes)
    screen.refresh()


def _prompt(screen, label: str) -> str:
    import curses

    height, width = screen.getmaxyx()
    curses.echo()
    curses.curs_set(1)
    try:
        screen.move(height - 1, 0)
        screen.clrtoeol()
        screen.addnstr(height - 1, 0, label, max(1, width - 1))
        value = screen.getstr(height - 1, len(label), max(1, width - len(label) - 1))
        return value.decode("utf-8", errors="replace")
    finally:
        curses.noecho()
        curses.curs_set(0)


def _details(screen, tool: TuiTool) -> None:
    screen.erase()
    height, width = screen.getmaxyx()
    lines = [
        tool.name,
        f"Version: {tool.version or '-'}",
        f"Source: {'Official Arch' if isinstance(tool, ArchTool) else 'BlackArch'}",
        f"Category: {_category(tool)}",
        f"Website: {tool.website or '-'}",
        "",
        tool.description,
        "",
        "Press any key to return.",
    ]
    row = 0
    for value in lines:
        for wrapped in _wrap(value, max(10, width - 1)):
            if row >= height - 1:
                break
            screen.addnstr(row, 0, wrapped, max(1, width - 1))
            row += 1
    screen.refresh()
    screen.getch()


def _selection_review(screen, state: TuiState) -> None:
    value = state.selection_summary()
    screen.erase()
    height, width = screen.getmaxyx()
    lines = [
        "Selection review",
        f"Selected: {value['selected_count']}",
        f"Already installed: {value['installed_count']}",
        f"Pending installs: {value['pending_install_count']}",
        f"Unknown install state: {value['unknown_install_count']}",
        "",
        *value["selected"],
        "",
        "Press any key to return.",
    ]
    for row, line in enumerate(lines[: max(1, height - 1)]):
        screen.addnstr(row, 0, str(line), max(1, width - 1))
    screen.refresh()
    screen.getch()


def _wrap(value: str, width: int) -> list[str]:
    if not value:
        return [""]
    words = value.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if len(candidate) <= width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


MIN_INSTALL_CENTER_HEIGHT = 24
MIN_INSTALL_CENTER_WIDTH = 80
ENTER_KEYS = frozenset({10, 13, 343})
UP_KEYS = frozenset({259, ord("k")})
DOWN_KEYS = frozenset({258, ord("j")})
ESCAPE = 27

HELP_BY_STAGE = {
    InstallCenterStage.READINESS: "Enter continue  s setup  ? help  q quit",
    InstallCenterStage.DISCOVER: (
        "/ search  arrows move  Space select  Enter inspect  f filter  "
        "c clear  r review"
    ),
    InstallCenterStage.INSPECT: "Space select  b back  r review  ? help",
    InstallCenterStage.REVIEW: "i install  w workspace  e export  b back  q cancel",
    InstallCenterStage.RESULT: "Enter return to search  q quit",
}

KEY_BINDINGS = {
    InstallCenterStage.READINESS: ("enter", "s", "?", "q"),
    InstallCenterStage.DISCOVER: (
        "/",
        "up",
        "down",
        "space",
        "enter",
        "f",
        "c",
        "r",
        "?",
        "q",
    ),
    InstallCenterStage.INSPECT: ("space", "b", "r", "?", "q"),
    InstallCenterStage.REVIEW: ("i", "w", "e", "b", "?", "q"),
    InstallCenterStage.RESULT: ("enter", "?", "q"),
}

FILTER_OPTIONS = {
    "source": ("all", "blackarch", "official-arch", "aur-metadata"),
    "category": ("all",),
    "installed": ("all", "yes", "no", "unknown"),
    "available": ("all", "yes", "no", "unknown"),
    "maintenance": ("all", "current", "stale", "archived", "unknown"),
}


def filter_options(
    field: str, candidates: Sequence[InstallCandidate]
) -> tuple[str, ...]:
    if field == "category":
        categories = {
            category for candidate in candidates for category in candidate.categories
        }
        return ("all", *sorted(categories))
    if field not in FILTER_OPTIONS:
        raise InstallCenterError(f"Unknown filter: {field}")
    return FILTER_OPTIONS[field]


def safe_addstr(
    screen,
    row: int,
    column: int,
    value: object,
    attributes: int = 0,
) -> None:
    height, width = screen.getmaxyx()
    if row < 0 or row >= height or column < 0 or column >= width:
        return
    text = str(value).replace("\n", " ")
    limit = max(0, width - column - 1)
    if not limit:
        return
    try:
        screen.addnstr(row, column, text, limit, attributes)
    except TypeError:
        screen.addnstr(row, column, text, limit)
    except Exception as exc:
        if exc.__class__.__module__ != "_curses":
            raise


def _boolean_label(value: bool | None) -> str:
    if value is None:
        return "unknown"
    return "yes" if value else "no"


def _maintenance_label(candidate: InstallCandidate) -> str:
    checked_at = candidate.maintenance_checked_at or "unknown"
    return (
        f"{candidate.maintenance_status} / {candidate.maintenance_freshness} "
        f"(checked {checked_at})"
    )


def _candidate_at(state: InstallCenterState) -> InstallCandidate | None:
    if not state.candidates:
        return None
    index = min(max(0, state.cursor), len(state.candidates) - 1)
    return state.candidates[index]


def _draw_readiness(screen, state: InstallCenterState) -> None:
    safe_addstr(screen, 0, 0, "BlackForge Install Center - readiness")
    if state.readiness is None:
        safe_addstr(screen, 2, 0, "Readiness has not been checked.")
        return
    row = 2
    for item in state.readiness.items:
        safe_addstr(
            screen,
            row,
            0,
            f"[{item.status:<7}] {item.key}: {item.summary}",
        )
        row += 1
    if state.readiness.actions:
        safe_addstr(screen, row + 1, 0, "Available setup actions:")
        for number, action in enumerate(state.readiness.actions, start=1):
            marker = "confirmation required" if action.requires_confirmation else "safe"
            safe_addstr(
                screen,
                row + 1 + number,
                2,
                f"{number}. {action.label} ({marker})",
            )


def _draw_discovery(screen, state: InstallCenterState) -> None:
    safe_addstr(
        screen,
        0,
        0,
        f"BlackForge Install Center - {len(state.candidates)} results / "
        f"{len(state.cart.items)} selected",
    )
    filters = ", ".join(f"{key}={value}" for key, value in state.filters) or "none"
    safe_addstr(screen, 1, 0, f"Search: {state.query or '*'} | Filters: {filters}")
    height, width = screen.getmaxyx()
    page_height = max(1, height - 4)
    identity_width = min(32, width - 54)
    start = max(
        0,
        min(state.cursor - page_height + 1, len(state.candidates) - page_height),
    )
    selected = set(state.cart.references)
    for row, candidate in enumerate(
        state.candidates[start : start + page_height], start=2
    ):
        index = start + row - 2
        marker = "[x]" if candidate.identity in selected else "[ ]"
        pointer = ">" if index == state.cursor else " "
        safe_addstr(
            screen,
            row,
            0,
            f"{pointer}{marker} {candidate.identity:<{identity_width}.{identity_width}} "
            f"maintenance={candidate.maintenance_status}/"
            f"{candidate.maintenance_freshness} "
            f"checked={candidate.maintenance_checked_at or 'unknown'} "
            f"installed={_boolean_label(candidate.installed):<7} "
            f"available={_boolean_label(candidate.available):<7}",
        )
    if not state.candidates:
        safe_addstr(screen, 3, 0, "No matching reviewed packages or metadata.")


def _draw_inspect(screen, state: InstallCenterState) -> None:
    candidate = next(
        (
            item
            for item in state.candidates
            if item.identity == state.selected_reference
        ),
        None,
    )
    safe_addstr(screen, 0, 0, "BlackForge Install Center - package details")
    if candidate is None:
        safe_addstr(screen, 2, 0, "The selected package is no longer available.")
        return
    rows = (
        ("Identity", candidate.identity),
        ("Source", f"{candidate.source}/{candidate.repository}"),
        ("Version", candidate.version or "unknown"),
        ("Download size", candidate.download_size_bytes or "unknown"),
        ("Installed size", candidate.installed_size_bytes or "unknown"),
        ("Commands", ", ".join(candidate.commands) or "unknown"),
        ("Categories", ", ".join(candidate.categories) or "unknown"),
        ("Maintenance", _maintenance_label(candidate)),
        ("File evidence", candidate.file_evidence),
        ("Runtime evidence", candidate.runtime_evidence),
        ("Health", candidate.health_summary),
        ("Description", candidate.description),
    )
    for row, (label, value) in enumerate(rows, start=2):
        safe_addstr(screen, row, 0, f"{label}: {value}")


def _draw_review(screen, state: InstallCenterState) -> None:
    safe_addstr(screen, 0, 0, "BlackForge Install Center - reviewed transaction")
    plan = state.plan
    if plan is None:
        safe_addstr(screen, 2, 0, "No reviewed plan is available.")
        return
    packages = tuple(getattr(plan, "packages", ()))
    download = sum(
        item.download_size_bytes or 0
        for item in packages
        if getattr(item, "download_size_bytes", None) is not None
    )
    installed = sum(
        item.installed_size_bytes or 0
        for item in packages
        if getattr(item, "installed_size_bytes", None) is not None
    )
    dependencies = sorted(
        {value for item in packages for value in getattr(item, "dependencies", ())}
    )
    conflicts = sorted(
        {value for item in packages for value in getattr(item, "conflicts", ())}
    )
    replaces = sorted(
        {value for item in packages for value in getattr(item, "replaces", ())}
    )
    removals = sorted(
        {value for item in packages for value in getattr(item, "removes", ())}
    )
    rows = (
        ("Requested", ", ".join(plan.requested)),
        ("Pacman targets", ", ".join(plan.requested_targets)),
        ("Resolved packages", len(packages)),
        ("Download bytes", download if packages else "unknown"),
        ("Installed bytes", installed if packages else "unknown"),
        ("Dependencies", ", ".join(dependencies) or "none"),
        ("Conflicts", ", ".join(conflicts) or "none"),
        ("Replacements", ", ".join(replaces) or "none"),
        ("Removals", ", ".join(removals) or "none"),
        (
            "Snapshot",
            f"{plan.snapshot.policy}; ready={plan.snapshot.ready}",
        ),
        ("Command", " ".join(plan.apply_argv)),
        ("Warnings", "; ".join(plan.warnings) or "none"),
        ("Digest", plan.digest),
    )
    for row, (label, value) in enumerate(rows, start=2):
        safe_addstr(screen, row, 0, f"{label}: {value}")


def _draw_result(screen, state: InstallCenterState) -> None:
    safe_addstr(screen, 0, 0, "BlackForge Install Center - result")
    result = state.result
    if result is None:
        safe_addstr(screen, 2, 0, "No result is available.")
        return
    safe_addstr(screen, 2, 0, f"Result: {result.kind}")
    safe_addstr(screen, 3, 0, result.message)
    if result.path is not None:
        safe_addstr(screen, 4, 0, f"Path: {result.path}")
    if result.setup is not None:
        safe_addstr(screen, 5, 0, f"Setup status: {result.setup.status}")
    operation = result.operation
    if operation is not None:
        safe_addstr(screen, 5, 0, f"Operation status: {operation.status}")
        if operation.record is not None:
            safe_addstr(
                screen,
                6,
                0,
                f"Transaction: {operation.record.transaction_id}",
            )
            safe_addstr(screen, 7, 0, f"Phase: {operation.record.phase}")
            safe_addstr(
                screen,
                8,
                0,
                f"Actual changes: {len(operation.record.actual_changes)}",
            )
            if operation.record.phase in {"diverged", "needs-review"}:
                safe_addstr(
                    screen,
                    9,
                    0,
                    "Recovery: inspect transaction history; BlackForge will not guess.",
                )


def _draw_status_line(screen, message: str) -> None:
    height, _width = screen.getmaxyx()
    safe_addstr(screen, height - 1, 0, message)


INSTALL_CENTER_DRAWERS = {
    InstallCenterStage.READINESS: _draw_readiness,
    InstallCenterStage.DISCOVER: _draw_discovery,
    InstallCenterStage.INSPECT: _draw_inspect,
    InstallCenterStage.REVIEW: _draw_review,
    InstallCenterStage.RESULT: _draw_result,
}


def _draw_install_center(screen, state: InstallCenterState) -> None:
    screen.erase()
    INSTALL_CENTER_DRAWERS[state.stage](screen, state)
    _draw_status_line(screen, state.error or HELP_BY_STAGE[state.stage])
    screen.refresh()


def _read_text(screen, label: str) -> str:
    value: list[str] = []
    while True:
        _draw_status_line(screen, f"{label}{''.join(value)}")
        screen.refresh()
        key = screen.getch()
        if key in ENTER_KEYS:
            return "".join(value).strip()
        if key in {ESCAPE}:
            return ""
        if key in {8, 127, 263}:
            if value:
                value.pop()
        elif 32 <= key <= 126:
            value.append(chr(key))


def _screen_confirmer(screen, prompt: str) -> bool:
    _draw_status_line(screen, f"{prompt} [y/N]")
    screen.refresh()
    return screen.getch() in {ord("y"), ord("Y")}


def _set_visible_error(controller: InstallCenterController, message: str) -> None:
    controller.state = replace(controller.state, error=message)


def _handle_readiness_input(
    screen, controller: InstallCenterController, key: int
) -> bool:
    if key in ENTER_KEYS:
        controller.continue_to_discovery()
    elif key == ord("s"):
        report = controller.state.readiness
        actions = report.actions if report is not None else ()
        if not actions:
            _set_visible_error(controller, "No setup action is required")
        else:
            selected = actions[0]
            if len(actions) > 1:
                raw = _read_text(screen, f"Setup action 1-{len(actions)}: ")
                try:
                    selected = actions[int(raw) - 1]
                except (ValueError, IndexError):
                    raise InstallCenterError("Invalid setup action number") from None
            controller.apply_setup(
                selected.key,
                lambda prompt: _screen_confirmer(screen, prompt),
            )
    elif key in {ord("q"), ESCAPE}:
        controller.cancel()
        return True
    return False


def _handle_discovery_input(
    screen,
    controller: InstallCenterController,
    key: int,
    options: OperationOptions,
) -> bool:
    candidate = _candidate_at(controller.state)
    if key in UP_KEYS:
        controller.move(-1)
    elif key in DOWN_KEYS:
        controller.move(1)
    elif key == ord("/"):
        controller.search(_read_text(screen, "Search: "))
    elif key == ord(" ") and candidate is not None:
        controller.toggle(candidate.identity)
    elif key in ENTER_KEYS and candidate is not None:
        controller.inspect(candidate.identity)
    elif key == ord("r"):
        controller.review(options)
    elif key == ord("f"):
        field = _read_text(
            screen,
            "Filter (source/category/installed/available/maintenance): ",
        )
        values = filter_options(field, controller.state.candidates)
        value = _read_text(screen, f"{field} ({'/'.join(values)}): ")
        controller.set_filter(field, value)
    elif key == ord("c"):
        field = _read_text(screen, "Clear filter: ")
        controller.clear_filter(field)
    elif key == ord("F"):
        expression = _read_text(screen, "Legacy filter field=value: ")
        if "=" not in expression:
            raise InstallCenterError("A legacy filter must use field=value")
        field, value = expression.split("=", maxsplit=1)
        controller.set_filter(field.strip(), value.strip())
    elif key in {ord("q"), ESCAPE}:
        controller.cancel()
        return True
    return False


def _handle_inspect_input(
    controller: InstallCenterController,
    key: int,
    options: OperationOptions,
) -> bool:
    selected = controller.state.selected_reference
    if key == ord(" ") and selected is not None:
        controller.toggle(selected)
    elif key == ord("r"):
        controller.review(options)
    elif key in {ord("b"), ESCAPE}:
        controller.search(controller.state.query)
    elif key == ord("q"):
        controller.cancel()
        return True
    return False


def _handle_review_input(
    screen,
    controller: InstallCenterController,
    key: int,
    options: OperationOptions,
) -> bool:
    if key == ord("i"):
        controller.install(
            options,
            lambda prompt: _screen_confirmer(screen, prompt),
        )
        return controller.state.stage is InstallCenterStage.RESULT
    if key == ord("w"):
        path = _read_text(screen, "Workspace path: ")
        if not path:
            raise InstallCenterError("A workspace path is required")
        controller.save_workspace(Path(path))
        return True
    if key == ord("e"):
        path = _read_text(screen, "Plan export path: ")
        if not path:
            raise InstallCenterError("A plan export path is required")
        controller.export_plan(Path(path))
        return True
    if key in {ord("b"), ESCAPE}:
        controller.search(controller.state.query)
    elif key == ord("q"):
        controller.cancel()
        return True
    return False


def _handle_result_input(
    controller: InstallCenterController, key: int
) -> bool:
    if key in {ord("q"), ESCAPE}:
        return True
    if key in ENTER_KEYS:
        controller.search(controller.state.query)
    return False


def run_install_center(
    controller: InstallCenterController,
    screen_factory=None,
) -> InstallCenterState:
    """Run the goal-complete Install Center without putting logic in curses."""

    if screen_factory is None:
        try:
            import curses
        except ImportError as exc:
            raise TuiError(
                "The full-screen interface requires curses on Linux; use "
                "`blackforge search` and `blackforge install` instead"
            ) from exc
        screen_factory = curses.wrapper
    options = OperationOptions()

    def application(screen) -> InstallCenterState:
        height, width = screen.getmaxyx()
        if height < MIN_INSTALL_CENTER_HEIGHT or width < MIN_INSTALL_CENTER_WIDTH:
            raise TuiError(
                "The Install Center needs an 80x24 terminal; use `blackforge search` "
                "and `blackforge install` in this terminal"
            )
        try:
            screen.keypad(True)
        except AttributeError:
            pass
        controller.start()
        while True:
            _draw_install_center(screen, controller.state)
            key = screen.getch()
            try:
                if controller.state.stage is InstallCenterStage.READINESS:
                    done = _handle_readiness_input(screen, controller, key)
                elif controller.state.stage is InstallCenterStage.DISCOVER:
                    done = _handle_discovery_input(
                        screen, controller, key, options
                    )
                elif controller.state.stage is InstallCenterStage.INSPECT:
                    done = _handle_inspect_input(controller, key, options)
                elif controller.state.stage is InstallCenterStage.REVIEW:
                    done = _handle_review_input(screen, controller, key, options)
                else:
                    done = _handle_result_input(controller, key)
            except InstallCenterError as exc:
                _set_visible_error(controller, str(exc))
                done = False
            if done:
                _draw_install_center(screen, controller.state)
                return controller.state

    try:
        return screen_factory(application)
    except TuiError:
        raise
    except Exception as exc:
        if exc.__class__.__module__ == "_curses":
            raise TuiError(
                "Unable to open the Install Center; use `blackforge search` and "
                "`blackforge install` instead"
            ) from exc
        raise

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TypeAlias

from .models import Tool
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

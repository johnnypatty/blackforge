"""Terminal-independent Install Center state and actions."""

from __future__ import annotations

import platform
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path

from .backend import PacmanBackend
from .operations import (
    Confirmer,
    OperationOptions,
    OperationResult,
    execute_operation,
    prepare_operation,
)
from .plan_v2 import TransactionPlan
from .sources import SourceQualifiedReference
from .transactions import TransactionJournal
from .workspaces import WorkspaceManifestV2

_FILTER_FIELDS = frozenset(
    {"source", "category", "installed", "available", "maintenance"}
)
_FILTER_VALUES = {
    "source": frozenset({"all", "blackarch", "official-arch", "aur-metadata"}),
    "installed": frozenset({"all", "yes", "no", "unknown"}),
    "available": frozenset({"all", "yes", "no", "unknown"}),
    "maintenance": frozenset(
        {"all", "current", "stale", "archived", "unknown"}
    ),
}
_CATEGORY = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


class InstallCenterError(RuntimeError):
    """Raised for a rejected Install Center action or transition."""


class InstallCenterStage(str, Enum):
    READINESS = "readiness"
    DISCOVER = "discover"
    INSPECT = "inspect"
    REVIEW = "review"
    RESULT = "result"


@dataclass(frozen=True, slots=True)
class ReadinessItem:
    key: str
    status: str
    summary: str
    action: str | None = None


@dataclass(frozen=True, slots=True)
class SetupAction:
    key: str
    label: str
    requires_confirmation: bool


@dataclass(frozen=True, slots=True)
class SetupOutcome:
    action: str
    status: str
    message: str


@dataclass(frozen=True, slots=True)
class ReadinessReport:
    platform: ReadinessItem
    pacman: ReadinessItem
    blackarch_repository: ReadinessItem
    keyring: ReadinessItem
    user_state: ReadinessItem
    completions: ReadinessItem
    actions: tuple[SetupAction, ...]

    @property
    def items(self) -> tuple[ReadinessItem, ...]:
        return (
            self.platform,
            self.pacman,
            self.blackarch_repository,
            self.keyring,
            self.user_state,
            self.completions,
        )


@dataclass(frozen=True, slots=True)
class InstallCandidate:
    identity: str
    install_ref: SourceQualifiedReference | None
    name: str
    source: str
    repository: str
    description: str
    categories: tuple[str, ...]
    commands: tuple[str, ...]
    version: str | None
    download_size_bytes: int | None
    installed_size_bytes: int | None
    installed: bool | None
    available: bool | None
    maintenance_group: str
    maintenance_status: str
    file_evidence: str
    runtime_evidence: str
    health_summary: str
    installable: bool
    maintenance_freshness: str = "unknown"
    maintenance_checked_at: str | None = None

    def __post_init__(self) -> None:
        if self.installable != (self.install_ref is not None):
            raise InstallCenterError(
                "Installable candidates require a reviewed source reference"
            )
        if self.install_ref is not None and self.install_ref.identity != self.identity:
            raise InstallCenterError("Candidate identity disagrees with its source")


@dataclass(frozen=True, slots=True)
class InstallCart:
    items: tuple[SourceQualifiedReference, ...] = ()

    @property
    def references(self) -> tuple[str, ...]:
        return tuple(item.identity for item in self.items)

    def toggled(self, reference: SourceQualifiedReference) -> InstallCart:
        values = {item.identity: item for item in self.items}
        if reference.identity in values:
            values.pop(reference.identity)
        else:
            values[reference.identity] = reference
        return InstallCart(tuple(values[key] for key in sorted(values)))


@dataclass(frozen=True, slots=True)
class InstallCenterResult:
    kind: str
    message: str
    path: Path | None = None
    operation: OperationResult | None = None
    setup: SetupOutcome | None = None


@dataclass(frozen=True, slots=True)
class InstallCenterState:
    stage: InstallCenterStage = InstallCenterStage.READINESS
    readiness: ReadinessReport | None = None
    query: str = ""
    filters: tuple[tuple[str, str], ...] = ()
    candidates: tuple[InstallCandidate, ...] = ()
    cursor: int = 0
    cart: InstallCart = InstallCart()
    selected_reference: str | None = None
    plan: TransactionPlan | None = None
    error: str | None = None
    result: InstallCenterResult | None = None


@dataclass(frozen=True, slots=True)
class InstallCenterServices:
    backend: PacmanBackend
    journal: TransactionJournal
    readiness: Callable[[], ReadinessReport]
    apply_setup: Callable[[SetupAction, Confirmer], SetupOutcome]
    search: Callable[[str, Mapping[str, str]], Sequence[InstallCandidate]]
    save_workspace: Callable[
        [Path, Sequence[SourceQualifiedReference], bool], WorkspaceManifestV2
    ]
    export_plan: Callable[[Path, TransactionPlan], Path]
    resolve_reference: Callable[[str], SourceQualifiedReference]


def probe_readiness(
    backend: object,
    *,
    home: Path | None = None,
    system_name: str | None = None,
) -> ReadinessReport:
    """Return the six canonical readiness checks without changing the host."""

    user_home = home or Path.home()
    linux = (system_name or platform.system()) == "Linux"
    supported = bool(getattr(backend, "supported", False))
    repo_enabled = bool(getattr(backend, "repo_enabled", False))
    keyring_root = getattr(backend, "keyring_root", Path("/etc/pacman.d/gnupg"))
    keyring_ready = keyring_root.is_dir() if supported else None
    completion_paths = (
        user_home / ".local/share/bash-completion/completions/blackforge",
        user_home / ".local/share/zsh/site-functions/_blackforge",
        user_home / ".config/fish/completions/blackforge.fish",
    )
    completions_ready = any(path.is_file() for path in completion_paths)

    def item(
        key: str,
        ready: bool | None,
        ready_summary: str,
        missing_summary: str,
        *,
        action: str | None = None,
    ) -> ReadinessItem:
        status = "ready" if ready is True else "missing" if ready is False else "unknown"
        return ReadinessItem(
            key,
            status,
            ready_summary if ready is True else missing_summary,
            action if ready is False else None,
        )

    actions = (
        ()
        if repo_enabled or not supported
        else (SetupAction("enable-blackarch", "Enable BlackArch", True),)
    )
    return ReadinessReport(
        platform=item(
            "platform",
            linux,
            "Linux host detected",
            "BlackForge package operations require Linux",
        ),
        pacman=item(
            "pacman",
            supported,
            "pacman and sudo are available",
            "Install pacman and sudo on Arch Linux",
        ),
        blackarch_repository=item(
            "blackarch_repository",
            repo_enabled if supported else None,
            "BlackArch repository is configured",
            "BlackArch is optional; official Arch tools remain available",
            action="enable-blackarch",
        ),
        keyring=item(
            "keyring",
            keyring_ready,
            "Pacman keyring state is present",
            "Pacman keyring readiness could not be proven",
        ),
        user_state=ReadinessItem(
            "user_state",
            "ready",
            "User-local state will be created only by confirmed actions",
        ),
        completions=item(
            "completions",
            completions_ready,
            "A user-local completion file is installed",
            "Shell completions are optional and not installed user-locally",
        ),
        actions=actions,
    )


def validate_filter_update(
    filters: Mapping[str, str], field: str, value: str
) -> dict[str, str]:
    if field not in _FILTER_FIELDS:
        raise InstallCenterError(f"Unknown filter: {field}")
    if field == "category":
        valid = value == "all" or bool(_CATEGORY.fullmatch(value))
    else:
        valid = value in _FILTER_VALUES[field]
    if not valid:
        raise InstallCenterError(f"Invalid {field} filter value: {value}")
    result = dict(filters)
    if value == "all":
        result.pop(field, None)
    else:
        result[field] = value
    return result


def require_candidate(
    candidates: Sequence[InstallCandidate], identity: str
) -> InstallCandidate:
    for candidate in candidates:
        if candidate.identity == identity:
            return candidate
    raise InstallCenterError(f"Package is not in the current results: {identity}")


def require_installable(
    candidates: Sequence[InstallCandidate],
    identity: str,
    resolve_reference: Callable[[str], SourceQualifiedReference],
) -> SourceQualifiedReference:
    candidate = require_candidate(candidates, identity)
    if not candidate.installable or candidate.install_ref is None:
        raise InstallCenterError(
            f"{identity} is metadata-only and cannot be selected for installation"
        )
    try:
        reviewed = resolve_reference(candidate.identity)
    except RuntimeError as exc:
        raise InstallCenterError(str(exc)) from exc
    if reviewed != candidate.install_ref:
        raise InstallCenterError(
            f"{identity} does not match its reviewed catalog identity"
        )
    return reviewed


def require_reviewed_plan(plan: TransactionPlan | None) -> TransactionPlan:
    if plan is None:
        raise InstallCenterError("Review an installation plan first")
    return plan


def require_readiness(report: ReadinessReport | None) -> ReadinessReport:
    if report is None:
        raise InstallCenterError("Run readiness checks first")
    return report


def require_setup_action(
    actions: Sequence[SetupAction], action_key: str
) -> SetupAction:
    for action in actions:
        if action.key == action_key:
            return action
    raise InstallCenterError(f"Unknown setup action: {action_key}")


class InstallCenterController:
    def __init__(self, services: InstallCenterServices) -> None:
        self.services = services
        self.state = InstallCenterState()

    def _set(self, **changes: object) -> InstallCenterState:
        self.state = replace(self.state, **changes)
        return self.state

    def start(self) -> InstallCenterState:
        report = self.services.readiness()
        return self._set(
            stage=InstallCenterStage.READINESS,
            readiness=report,
            error=None,
            result=None,
        )

    def continue_to_discovery(self) -> InstallCenterState:
        return self.search("")

    def apply_setup(
        self, action_key: str, confirmer: Confirmer
    ) -> InstallCenterState:
        report = require_readiness(self.state.readiness)
        action = require_setup_action(report.actions, action_key)
        outcome = self.services.apply_setup(action, confirmer)
        refreshed = self.services.readiness()
        return self._set(
            stage=InstallCenterStage.READINESS,
            readiness=refreshed,
            error=None,
            result=InstallCenterResult(
                kind="setup",
                message=outcome.message,
                setup=outcome,
            ),
        )

    def search(self, query: str) -> InstallCenterState:
        candidates = tuple(
            sorted(
                self.services.search(query, dict(self.state.filters)),
                key=lambda item: item.identity,
            )
        )
        return self._set(
            stage=InstallCenterStage.DISCOVER,
            query=query,
            candidates=candidates,
            cursor=0,
            selected_reference=None,
            error=None,
            result=None,
        )

    def set_filter(self, field: str, value: str) -> InstallCenterState:
        filters = validate_filter_update(dict(self.state.filters), field, value)
        self._set(filters=tuple(sorted(filters.items())))
        return self.search(self.state.query)

    def clear_filter(self, field: str) -> InstallCenterState:
        if field not in _FILTER_FIELDS:
            raise InstallCenterError(f"Unknown filter: {field}")
        filters = dict(self.state.filters)
        filters.pop(field, None)
        self._set(filters=tuple(sorted(filters.items())))
        return self.search(self.state.query)

    def move(self, delta: int) -> InstallCenterState:
        upper = max(0, len(self.state.candidates) - 1)
        return self._set(cursor=min(upper, max(0, self.state.cursor + delta)))

    def inspect(self, identity: str) -> InstallCenterState:
        require_candidate(self.state.candidates, identity)
        return self._set(
            stage=InstallCenterStage.INSPECT,
            selected_reference=identity,
            error=None,
        )

    def toggle(self, identity: str) -> InstallCenterState:
        reference = require_installable(
            self.state.candidates,
            identity,
            self.services.resolve_reference,
        )
        return self._set(cart=self.state.cart.toggled(reference), error=None)

    def review(self, options: OperationOptions) -> InstallCenterState:
        if not self.state.cart.items:
            raise InstallCenterError("Select at least one installable package")
        plan = prepare_operation(
            "install",
            self.state.cart.references,
            self.services.backend,
            options,
        )
        return self._set(
            stage=InstallCenterStage.REVIEW,
            plan=plan,
            error=None,
            result=None,
        )

    def install(
        self, options: OperationOptions, confirmer: Confirmer
    ) -> InstallCenterState:
        plan = require_reviewed_plan(self.state.plan)
        result = execute_operation(
            plan,
            self.services.backend,
            self.services.journal,
            options,
            confirmer=confirmer,
        )
        return self._set(
            stage=InstallCenterStage.RESULT,
            error=None,
            result=InstallCenterResult(
                kind="install",
                message=result.status,
                operation=result,
            ),
        )

    def save_workspace(
        self, path: Path, *, force: bool = False
    ) -> InstallCenterState:
        if not self.state.cart.items:
            raise InstallCenterError("Select at least one installable package")
        self.services.save_workspace(path, self.state.cart.items, force)
        return self._set(
            stage=InstallCenterStage.RESULT,
            error=None,
            result=InstallCenterResult(
                kind="workspace",
                message="Workspace saved",
                path=path,
            ),
        )

    def export_plan(self, path: Path) -> InstallCenterState:
        written = self.services.export_plan(
            path,
            require_reviewed_plan(self.state.plan),
        )
        return self._set(
            stage=InstallCenterStage.RESULT,
            error=None,
            result=InstallCenterResult(
                kind="export",
                message="Plan exported",
                path=written,
            ),
        )

    def cancel(self) -> InstallCenterState:
        return self._set(
            stage=InstallCenterStage.RESULT,
            error=None,
            result=InstallCenterResult(kind="cancelled", message="Cancelled"),
        )

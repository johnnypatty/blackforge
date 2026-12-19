from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from .app_state import AppStateError
from .audit import SecurityAuditError
from .aur import AurError
from .backend import BackendError, PacmanBackend
from .catalog import CatalogError
from .commands import CliUsageError, build_parser, dispatch, portable
from .commands.context import CommandContext
from .community import CommunityPresetError
from .dashboard import DashboardError
from .doctor import DoctorRepairError
from .environment import EnvironmentFileError
from .history import HistoryError
from .lockfiles import LockfileError
from .maintenance import MaintenanceError
from .mirrors import MirrorError
from .output import emit_json, error
from .planner import PlannerError
from .presets import PresetError
from .profile import ProfileError
from .repository import RepositoryError
from .self_update import SelfUpdateError
from .snapshots import SnapshotError
from .sources import SourceError
from .transactions import TransactionError
from .tui import TuiError
from .updates import UpdateError
from .workspaces import WorkspaceError


def _parser() -> argparse.ArgumentParser:
    return build_parser()


def _normalize_global_options(argv: Sequence[str]) -> list[str]:
    values = list(argv)
    global_flags = {
        "--json",
        "--dry-run",
        "--read-only",
        "-y",
        "--yes",
        "--no-color",
        "--version",
    }
    hoisted: list[str] = []
    remaining: list[str] = []
    index = 0
    while index < len(values):
        value = values[index]
        if value == "--":
            remaining.extend(values[index:])
            break
        if value in global_flags:
            hoisted.append(value)
        elif value == "--catalog":
            if index + 1 >= len(values):
                remaining.append(value)
            else:
                hoisted.extend((value, values[index + 1]))
                index += 1
        elif value.startswith("--catalog="):
            hoisted.append(value)
        else:
            remaining.append(value)
        index += 1
    return [*hoisted, *remaining]


def run(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    raw_argv = list(argv) if argv is not None else sys.argv[1:]
    json_requested = "--json" in raw_argv
    try:
        args = parser.parse_args(_normalize_global_options(raw_argv))
        if not args.command:
            if sys.stdin.isatty():
                args.command = "interactive"
            else:
                parser.print_help()
                print(
                    "\nStart here:\n  blackforge search nmap\n  blackforge setup check\n  blackforge --dry-run install arch:extra/nmap"
                )
                return 0
        try:
            portable.check_mode(args)
        except ValueError as exc:
            raise CliUsageError(message=str(exc), usage=parser.format_usage()) from exc
    except CliUsageError as exc:
        if json_requested:
            emit_json(
                {
                    "error": {
                        "kind": "usage",
                        "message": exc.message,
                        "exit_code": 2,
                    }
                }
            )
            print(f"blackforge: {exc.message}", file=sys.stderr)
        else:
            print(exc.usage, file=sys.stderr, end="")
            print(f"blackforge: error: {exc.message}", file=sys.stderr)
            raise SystemExit(2) from exc
        return 2
    return dispatch(args, CommandContext(args, parser, PacmanBackend))


def main() -> None:
    try:
        raise SystemExit(run())
    except (
        AppStateError,
        AurError,
        BackendError,
        CatalogError,
        CommunityPresetError,
        DashboardError,
        DoctorRepairError,
        EnvironmentFileError,
        HistoryError,
        LockfileError,
        MaintenanceError,
        MirrorError,
        PlannerError,
        PresetError,
        ProfileError,
        RepositoryError,
        SecurityAuditError,
        SelfUpdateError,
        SnapshotError,
        SourceError,
        TransactionError,
        TuiError,
        UpdateError,
        WorkspaceError,
    ) as exc:
        error(str(exc))
        raise SystemExit(2) from exc
    except KeyboardInterrupt:
        error("cancelled")
        raise SystemExit(130) from None
    except BrokenPipeError:
        try:
            sys.stdout.close()
        finally:
            raise SystemExit(0) from None
    except OSError as exc:
        error(f"operating system error: {exc}")
        raise SystemExit(2) from exc

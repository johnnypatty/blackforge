from __future__ import annotations

import argparse

from ..backend import PacmanBackend
from ..history import HistoryError, HistoryStore, plan_undo
from ..output import emit_json, table
from ..planner import plan_remove
from .common import _confirm, _positive_int
from .context import CommandContext, CommandSpec
from .package_support import (
    _display_plan,
    _recorded_package_operation,
    _ref_target,
    _target_name,
)


def _history_payload(record) -> dict[str, object]:
    return record.to_dict()


def _handle_history(
    args: argparse.Namespace, backend: PacmanBackend, store: HistoryStore
) -> int:
    if args.history_command == "list":
        records = list(reversed(store.records()))[: args.limit]
        if args.json:
            emit_json([_history_payload(record) for record in records])
        else:
            table(
                ["Transaction", "When", "Action", "Outcome", "Packages"],
                (
                    (
                        record.transaction_id,
                        record.created_at,
                        record.action,
                        record.outcome,
                        len(record.packages),
                    )
                    for record in records
                ),
            )
        return 0
    record = store.get(args.transaction_id)
    if args.history_command == "show":
        if args.json:
            emit_json(_history_payload(record))
        else:
            table(
                ["Package", "Change", "Before", "After"],
                (
                    (
                        change.ref.qualified,
                        change.action,
                        change.before_version or "-",
                        change.after_version or "-",
                    )
                    for change in record.packages
                ),
            )
        return 0
    undo = plan_undo(record)
    if not args.apply or args.dry_run:
        if args.json:
            emit_json(undo.to_dict())
        else:
            table(
                ["Package", "Undo action", "Exact", "Reason"],
                (
                    (
                        step.ref.qualified,
                        step.action,
                        step.exact,
                        step.reason,
                    )
                    for step in undo.steps
                ),
            )
            print("\nPlan only: exact downgrades are never guessed.")
        return 0
    if not undo.automatic_execution_supported:
        raise HistoryError(
            "This transaction cannot be fully undone automatically. Review the "
            "plan; BlackForge will not apply a partial or guessed rollback."
        )
    removable = [
        step
        for step in undo.steps
        if step.action == "remove-newly-installed" and step.exact
    ]
    if not removable:
        raise HistoryError(
            "This transaction has no newly installed packages that can be safely removed"
        )
    backend.require_supported()
    installed = backend.installed_packages()
    changes = {change.ref.qualified: change for change in record.packages}
    targets: list[str] = []
    names: list[str] = []
    for step in removable:
        target = _ref_target(step.ref)
        name = _target_name(target)
        current_version = installed.get(name)
        if current_version is None:
            continue
        expected_version = changes[step.ref.qualified].after_version
        if current_version != expected_version:
            raise HistoryError(
                f"{step.ref.qualified} changed after transaction "
                f"{record.transaction_id}: recorded {expected_version}, "
                f"currently {current_version}. Refusing automatic removal."
            )
        targets.append(target)
        names.append(name)
    if not names:
        print("The newly installed packages are already absent; nothing to undo.")
        return 0
    value = plan_remove(names, backend=backend, assume_yes=args.yes)
    _display_plan(value, False)
    if not args.yes and not _confirm(
        f"Remove {len(names)} package(s) newly installed by this transaction?"
    ):
        print("Cancelled.")
        return 1
    return _recorded_package_operation(
        backend,
        "undo",
        targets,
        lambda: backend.remove(names),
    )


def configure(parser: argparse.ArgumentParser) -> None:
    history_commands = parser.add_subparsers(dest="history_command", required=True)
    history_list = history_commands.add_parser("list", help="list recent transactions")
    history_list.add_argument(
        "--limit",
        type=_positive_int,
        default=25,
        help="maximum records to show (default: 25)",
    )
    history_show = history_commands.add_parser("show", help="show one transaction")
    history_show.add_argument("transaction_id", help="recorded transaction ID")
    history_undo = history_commands.add_parser(
        "undo",
        help="plan or apply the safest available inverse operation",
    )
    history_undo.add_argument("transaction_id", help="recorded transaction ID")
    history_undo.add_argument(
        "--apply",
        action="store_true",
        help="apply only a complete, exact, state-checked inverse",
    )


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    return _handle_history(args, context.backend, context.history)


SPEC = CommandSpec(
    "history",
    "inspect recorded package transactions and create safe undo plans",
    configure,
    handle,
)

from __future__ import annotations

import argparse

from ..backend import PacmanBackend
from ..history import HistoryError, HistoryStore, make_history_record
from ..operations import (
    OperationOptions,
    execute_operation,
    prepare_operation,
    render_confirmation,
)
from ..output import emit_json, table
from ..transactions import TransactionError, TransactionJournal
from .common import _confirm
from .context import CommandContext, CommandSpec
from .package_support import (
    _display_plan_v2,
    _operation_versions,
    _ref_target,
    _v2_reference,
)


def _handle_resume(
    args: argparse.Namespace,
    backend: PacmanBackend,
    journal: TransactionJournal,
    history: HistoryStore,
) -> int:
    requested_id = getattr(args, "transaction_id", None)
    failed = (
        journal.get(requested_id)
        if requested_id
        else next(
            (
                record
                for record in reversed(journal.records())
                if record.status == "failed"
            ),
            None,
        )
    )
    if failed is None:
        raise TransactionError(
            "No failed transaction is available to resume. Nothing changed. Run blackforge history list."
        )
    if failed.status != "failed":
        raise TransactionError(
            f"Transaction {failed.transaction_id} is {failed.status}, not failed"
        )
    metadata = journal.resume_metadata(failed.transaction_id)
    if not args.apply or args.dry_run:
        if args.json:
            emit_json(metadata.to_dict())
        else:
            table(
                ["Field", "Value"],
                (
                    ("Transaction", metadata.transaction_id),
                    ("Can resume", metadata.can_resume),
                    ("Attempt", f"{metadata.attempt}/{metadata.max_attempts}"),
                    ("Remaining", len(metadata.remaining_packages)),
                    ("Reason", metadata.reason),
                ),
            )
        return 0 if metadata.can_resume else 3
    backend.require_supported()
    targets = [_ref_target(ref) for ref in metadata.remaining_packages]
    operation = {
        "environment-import": "install",
        "install": "install",
        "remove": "remove",
        "undo": "remove",
        "upgrade": "upgrade",
    }.get(failed.action)
    if operation is None:
        raise TransactionError(f"Automatic resume is unsupported for {failed.action!r}")
    references = [_v2_reference(target) for target in targets]
    options = OperationOptions(
        assume_yes=True,
        max_download_attempts=1,
    )
    plan = prepare_operation(operation, references, backend, options)
    _display_plan_v2(plan, as_json=False)
    if not getattr(args, "yes", False) and not _confirm(render_confirmation(plan)):
        print("Cancelled.")
        return 1
    pending = journal.resume(failed.transaction_id)
    try:
        outcome = execute_operation(
            plan,
            backend,
            journal,
            options,
            confirmer=lambda _prompt: True,
        )
    except BaseException as exc:
        journal.mark_failed(pending.transaction_id, exc)
        raise
    if outcome.status == "completed" and outcome.record is not None:
        journal.mark_completed(pending.transaction_id)
        try:
            history.append(
                make_history_record(
                    pending.transaction_id,
                    pending.action,
                    _operation_versions(dict(outcome.record.installed_before), targets),
                    _operation_versions(dict(outcome.record.installed_after), targets),
                )
            )
        except HistoryError as exc:
            print(
                "Warning: resumed package operation succeeded but history was "
                f"not saved: {exc}"
            )
        print(f"Transaction {pending.transaction_id} completed.")
        return 0
    result = outcome.record.result if outcome.record is not None else None
    detail = (
        result.error
        if result is not None and result.error
        else f"Safe resume ended in {outcome.status!r}; no blind retry was attempted"
    )
    journal.mark_failed(pending.transaction_id, detail)
    if result is not None and result.returncode is not None:
        return result.returncode
    return 3 if outcome.status in {"drifted", "diverged", "needs-review"} else 1


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "transaction_id",
        nargs="?",
        help="specific transaction ID (default: newest failed transaction)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="resume when the recorded failure and retry limit permit it",
    )


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    return _handle_resume(args, context.backend, context.journal, context.history)


SPEC = CommandSpec(
    "resume",
    "inspect or resume a retryable failed package transaction",
    configure,
    handle,
)

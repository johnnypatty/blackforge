from __future__ import annotations

import argparse
from collections.abc import Sequence

from ..backend import BackendError, PacmanBackend, validate_package_names
from ..catalog import Catalog, CatalogError, bundled_catalog
from ..environment import PackageRef
from ..history import HistoryError, HistoryStore, make_history_record
from ..operations import OperationOptions, execute_operation, prepare_operation
from ..output import command_preview, emit_json, table
from ..profile import read_profile
from ..sources import (
    InstallReferenceResolver,
    SourceError,
    bundled_arch_catalog,
    is_curated_arch_tool,
    list_arch_tools,
    resolve_arch_tool,
)
from ..transactions import TransactionJournal
from .common import _confirm


def _resolve_package_target(catalog: Catalog, reference: str) -> str:
    if reference.startswith(("blackarch:", "arch:")):
        try:
            return (
                InstallReferenceResolver(
                    blackarch=catalog,
                    arch=bundled_arch_catalog(),
                )
                .resolve_many((reference,))[0]
                .package_target
            )
        except SourceError as exc:
            raise CatalogError(str(exc)) from exc
    if reference in catalog.by_name:
        return reference
    try:
        return resolve_arch_tool(reference).package_target
    except SourceError as exc:
        raise CatalogError(
            f"Unknown BlackArch or curated official Arch package: {reference}"
        ) from exc


def _resolve_package_targets(catalog: Catalog, references: Sequence[str]) -> list[str]:
    targets: list[str] = []
    seen: set[str] = set()
    for reference in references:
        target = _resolve_package_target(catalog, reference)
        if target not in seen:
            targets.append(target)
            seen.add(target)
    if not targets:
        raise CatalogError("At least one package is required")
    return targets


def _resolve_removal_names(catalog: Catalog, references: Sequence[str]) -> list[str]:
    names: list[str] = []
    for value in references:
        if (
            value.startswith(("arch:", "blackarch:"))
            or "/" in value
            or value in catalog.by_name
            or is_curated_arch_tool(value)
        ):
            name = _target_name(_resolve_package_target(catalog, value))
        else:
            name = validate_package_names([value])[0]
        if name not in names:
            names.append(name)
    return names


def _select_package_targets(args: argparse.Namespace, catalog: Catalog) -> list[str]:
    selectors = sum(
        (
            bool(args.names),
            bool(getattr(args, "category", None)),
            bool(getattr(args, "profile", None)),
        )
    )
    if selectors > 1:
        raise CatalogError(
            "Choose package names, --category, or --profile; do not combine them"
        )
    if args.names:
        return _resolve_package_targets(catalog, args.names)
    if getattr(args, "category", None):
        if args.category in catalog.categories:
            return [tool.name for tool in catalog.categories[args.category]]
        arch_tools = list_arch_tools(category=args.category)
        if arch_tools:
            return [tool.package_target for tool in arch_tools]
        raise CatalogError(f"Unknown category: {args.category}")
    if getattr(args, "profile", None):
        _, names = read_profile(args.profile)
        return _resolve_package_targets(catalog, names)
    raise CatalogError("Provide package names, --category, or --profile")


def _display_plan(plan, as_json: bool) -> None:
    if as_json:
        emit_json(plan.to_dict())
        return
    print(f"Operation: {plan.operation}")
    print(f"Packages: {len(plan.requested)} requested")
    print(f"Command: {command_preview(plan.command)}")
    if plan.dependencies:
        print("Resolved dependencies: " + ", ".join(plan.dependencies))
    if plan.conflicts:
        print("Conflicts: " + ", ".join(plan.conflicts))
    if plan.download_size_bytes is not None:
        print(f"Download: {_human_bytes(plan.download_size_bytes)}")
    if plan.installed_size_bytes is not None:
        print(f"Installed size: {_human_bytes(plan.installed_size_bytes)}")
    if plan.free_disk_bytes is not None:
        print(f"Free disk: {_human_bytes(plan.free_disk_bytes)}")
    for warning in plan.warnings:
        print(f"Warning: {warning}")


def _human_bytes(value: int) -> str:
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{value} B"


def _target_name(target: str) -> str:
    return target.split("/", 1)[-1]


def _target_ref(target: str) -> str:
    return f"arch:{_target_name(target)}" if "/" in target else f"blackarch:{target}"


def _v2_reference(target: str) -> str:
    if target.startswith(("arch:", "blackarch:")):
        return target
    if target.startswith("blackarch/"):
        return f"blackarch:{target.removeprefix('blackarch/')}"
    if "/" in target:
        return f"arch:{target}"
    arch_tool = bundled_arch_catalog().by_name.get(target)
    blackarch_tool = bundled_catalog().by_name.get(target)
    if arch_tool and blackarch_tool:
        raise BackendError(
            f"Bare package name {target!r} is ambiguous; qualify its source"
        )
    if arch_tool:
        return arch_tool.id
    return f"blackarch:{target}"


def _requires_blackarch(targets: Sequence[str]) -> bool:
    return any(
        "/" not in target or target.startswith("blackarch/") for target in targets
    )


def _supports_plan_v2(backend: object) -> bool:
    return all(
        callable(getattr(backend, name, None))
        for name in (
            "resolve_references",
            "operation_targets",
            "plan_evidence",
            "state_fingerprint",
            "require_signature_policy",
            "transaction_argv",
            "apply_transaction",
        )
    )


def _operation_versions(
    installed: dict[str, str],
    targets: Sequence[str],
) -> dict[str, str | None]:
    return {
        _target_ref(target): installed.get(_target_name(target)) for target in targets
    }


def _recorded_package_operation(
    backend: PacmanBackend,
    action: str,
    targets: Sequence[str],
    execute,
    *,
    retries: int = 0,
    purge: bool = False,
    snapshot_policy: str = "off",
) -> int:
    if isinstance(backend, PacmanBackend):
        if retries > 2:
            raise BackendError("--retries cannot exceed 2 in the safe transaction path")
        operation = {
            "environment-import": "install",
            "install": "install",
            "remove": "remove",
            "undo": "remove",
            "upgrade": "upgrade",
        }.get(action)
        if operation is None:
            raise BackendError(f"Unsupported package transaction action: {action}")
        options = OperationOptions(
            assume_yes=True,
            stage_downloads=retries > 0,
            snapshot_policy=snapshot_policy,
            purge=purge,
            max_download_attempts=retries + 1,
        )
        references = [_v2_reference(target) for target in targets]
        plan = prepare_operation(operation, references, backend, options)
        outcome = execute_operation(
            plan,
            backend,
            TransactionJournal(),
            options,
            confirmer=lambda _prompt: True,
        )
        if outcome.status == "completed" and outcome.record is not None:
            try:
                HistoryStore().append(
                    make_history_record(
                        outcome.record.transaction_id,
                        action,
                        _operation_versions(
                            dict(outcome.record.installed_before), targets
                        ),
                        _operation_versions(
                            dict(outcome.record.installed_after), targets
                        ),
                    )
                )
            except HistoryError as exc:
                print(
                    "Warning: package operation succeeded but history was not saved: "
                    f"{exc}"
                )
            return 0
        if outcome.status in {"drifted", "diverged", "needs-review"}:
            return 3
        if outcome.record and outcome.record.result.returncode is not None:
            return outcome.record.result.returncode
        return 1
    if retries > 9:
        raise BackendError("--retries cannot exceed 9")
    before = backend.installed_packages()
    references = [_target_ref(target) for target in targets]
    journal = TransactionJournal()
    transaction = journal.begin(
        action,
        references,
        max_attempts=retries + 1,
    )
    current = transaction
    while True:
        try:
            result = execute()
        except BaseException as exc:
            failed = journal.mark_failed(current.transaction_id, exc)
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            if not failed.retryable:
                raise
            current = journal.resume(current.transaction_id)
            print(
                f"Retrying after a recognized {failed.retry_category} failure "
                f"(attempt {current.attempt}/{current.max_attempts})..."
            )
            continue
        if result.returncode == 0:
            journal.mark_completed(current.transaction_id)
            break
        detail = (result.stderr or result.stdout).strip() or (
            f"pacman exited with status {result.returncode}"
        )
        failed = journal.mark_failed(current.transaction_id, detail)
        if not failed.retryable:
            return result.returncode
        current = journal.resume(current.transaction_id)
        print(
            f"Retrying after a recognized {failed.retry_category} failure "
            f"(attempt {current.attempt}/{current.max_attempts})..."
        )
    try:
        after = backend.installed_packages()
    except BackendError as exc:
        print(
            "Warning: the package operation succeeded, but its final installed "
            f"versions could not be recorded: {exc}"
        )
        return 0
    try:
        HistoryStore().append(
            make_history_record(
                transaction.transaction_id,
                action,
                _operation_versions(before, targets),
                _operation_versions(after, targets),
            )
        )
    except HistoryError as exc:
        print(f"Warning: package operation succeeded but history was not saved: {exc}")
    return 0


def _operation_result_exit_code(outcome) -> int:
    if outcome.status in {"completed", "preview", "cancelled"}:
        return 0
    if outcome.status in {"drifted", "diverged", "needs-review"}:
        return 1
    if outcome.record and outcome.record.result.returncode is not None:
        return 0 if outcome.record.result.returncode == 0 else 1
    return 1


def _display_plan_v2(plan, *, as_json: bool) -> None:
    if as_json:
        emit_json(plan.to_dict())
        return
    table(
        ["Plan", "Value"],
        (
            ("operation", plan.operation),
            ("requested", len(plan.requested)),
            ("resolved", len(plan.packages)),
            ("snapshot", plan.snapshot.policy),
            ("staged downloads", plan.stage_downloads),
            ("command", command_preview(plan.apply_argv)),
            ("digest", plan.digest),
        ),
    )
    for warning in plan.warnings:
        print(f"Warning: {warning}")


def _execute_primary_plan(
    operation: str,
    references: Sequence[str],
    backend: PacmanBackend,
    options: OperationOptions,
    *,
    as_json: bool,
) -> int:
    plan = prepare_operation(operation, references, backend, options)
    if not as_json or options.dry_run:
        _display_plan_v2(plan, as_json=as_json)
    if options.dry_run:
        return 0
    outcome = execute_operation(
        plan,
        backend,
        TransactionJournal(),
        options,
        confirmer=_confirm,
    )
    if as_json:
        payload: dict[str, object] = {
            "status": outcome.status,
            "plan_schema": plan.schema_version,
            "plan_digest": plan.digest,
        }
        if outcome.record is not None:
            payload.update(
                {
                    "transaction_id": outcome.record.transaction_id,
                    "transaction_phase": outcome.record.phase,
                    "actual_changes": [
                        change.to_dict() for change in outcome.record.actual_changes
                    ],
                }
            )
        if outcome.drift is not None:
            payload["drift"] = {
                "confirmed_digest": plan.digest,
                "current_digest": (
                    outcome.current_plan.digest if outcome.current_plan else None
                ),
                "changed_fields": list(outcome.drift.changed_fields),
            }
        emit_json(payload)
    elif outcome.status != "completed":
        print(f"Operation result: {outcome.status}")
        if outcome.record is not None:
            print(
                f"Recorded changes: {len(outcome.record.actual_changes)}. Review: blackforge history list"
            )
    return _operation_result_exit_code(outcome)


def _ref_target(ref: PackageRef, catalog: Catalog | None = None) -> str:
    if ref.source == "arch":
        return resolve_arch_tool(ref.name).package_target
    blackarch = catalog or bundled_catalog()
    if ref.name not in blackarch.by_name:
        raise CatalogError(
            f"{ref.qualified} is not present in the trusted BlackArch catalog"
        )
    return ref.name

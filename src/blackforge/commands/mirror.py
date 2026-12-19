from __future__ import annotations

import argparse
from pathlib import Path

from ..mirrors import (
    DEFAULT_MIRRORLIST,
    MirrorError,
    apply_mirror,
    list_mirrors,
    recommend_mirror,
    test_mirrors,
)
from ..output import emit_json, table
from .common import _confirm, _positive_int
from .context import CommandContext, CommandSpec


def _handle_mirror(args: argparse.Namespace) -> int:
    path = args.path or DEFAULT_MIRRORLIST
    if args.mirror_command == "list":
        mirrors = list_mirrors(path)
        if args.json:
            emit_json([mirror.to_dict() for mirror in mirrors])
        else:
            table(
                ["Enabled", "Scheme", "Supported", "URL", "Reason"],
                (
                    (
                        mirror.enabled,
                        mirror.scheme,
                        mirror.supported,
                        mirror.url,
                        mirror.reason,
                    )
                    for mirror in mirrors
                ),
            )
        return 0
    if args.mirror_command in {"test", "recommend"}:
        mirrors = list_mirrors(path)
        timeout = float(getattr(args, "timeout", 5))
        results = test_mirrors(mirrors, timeout=timeout)
        if args.mirror_command == "recommend":
            best = recommend_mirror(results)
            if best is None:
                raise MirrorError("No responsive HTTPS BlackArch mirror was found")
            if args.json:
                emit_json(best.to_dict())
            else:
                print(f"Recommended: {best.mirror.url} ({best.latency_ms:.1f} ms)")
            return 0
        if args.json:
            emit_json([result.to_dict() for result in results])
        else:
            table(
                ["Status", "Latency ms", "Enabled", "URL", "Error"],
                (
                    (
                        result.status,
                        result.latency_ms or "-",
                        result.mirror.enabled,
                        result.mirror.url,
                        result.error,
                    )
                    for result in results
                ),
            )
        return 0 if any(result.successful for result in results) else 3
    if args.dry_run:
        mirrors = list_mirrors(path)
        selected = next(
            (mirror for mirror in mirrors if mirror.url == args.url),
            None,
        )
        if selected is None:
            raise MirrorError("Selected mirror is not present in the mirror list")
        if selected.scheme != "https":
            raise MirrorError("Only HTTPS mirrors may be applied")
        would_change = not selected.enabled or any(
            mirror.enabled and mirror.url != selected.url for mirror in mirrors
        )
        payload = {
            "operation": "mirror-apply",
            "path": str(path),
            "selected_url": args.url,
            "would_change": would_change,
            "dry_run": True,
            "note": (
                "The mirror list was not changed. A backup is created only when "
                "the reviewed selection changes the file."
            ),
        }
        emit_json(payload) if args.json else table(
            ["Field", "Value"],
            payload.items(),
        )
        return 0
    approved = args.yes or _confirm(
        f"Select {args.url} in {path} and create a timestamped backup?"
    )
    if not approved:
        print("Cancelled.")
        return 1
    result = apply_mirror(
        path,
        args.url,
        approved=approved is True,
        expected_path=path,
    )
    if args.json:
        emit_json(result.to_dict())
    elif result.changed:
        print(f"Selected {result.selected_url}\nBackup: {result.backup}")
    else:
        print(f"{result.selected_url} is already selected; no file was changed.")
    return 0


def configure(parser: argparse.ArgumentParser) -> None:
    mirror_commands = parser.add_subparsers(dest="mirror_command", required=True)
    mirror_list = mirror_commands.add_parser("list", help="list configured mirrors")
    mirror_list.add_argument("--path", type=Path, help="alternate mirror-list path")
    mirror_test = mirror_commands.add_parser("test", help="measure HTTPS mirrors")
    mirror_test.add_argument("--path", type=Path, help="alternate mirror-list path")
    mirror_test.add_argument(
        "--timeout",
        type=_positive_int,
        default=5,
        help="per-request timeout in seconds (default: 5)",
    )
    mirror_recommend = mirror_commands.add_parser(
        "recommend",
        help="show the best responsive HTTPS mirror",
    )
    mirror_recommend.add_argument(
        "--path",
        type=Path,
        help="alternate mirror-list path",
    )
    mirror_apply = mirror_commands.add_parser(
        "apply",
        help="select one mirror after creating an atomic backup",
    )
    mirror_apply.add_argument("url", help="exact HTTPS URL already present in the list")
    mirror_apply.add_argument("--path", type=Path, help="alternate mirror-list path")


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    return _handle_mirror(args)


SPEC = CommandSpec(
    "mirror",
    "list, test, recommend, or safely select BlackArch mirrors",
    configure,
    handle,
)

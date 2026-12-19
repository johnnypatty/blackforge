from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from ..backend import BackendError
from ..output import emit_json, table
from ..sources import ArchTool


def _positive_int(value: str) -> int:
    try:
        result = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if result < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return result


def _retry_count(value: str) -> int:
    try:
        result = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if not 0 <= result <= 9:
        raise argparse.ArgumentTypeError("must be between 0 and 9")
    return result


def _confirm(prompt: str) -> bool:
    if not sys.stdin.isatty():
        raise BackendError("Confirmation requires a terminal; use --yes or --dry-run")
    answer = input(f"{prompt} [y/N] ").strip().casefold()
    return answer in {"y", "yes"}


def _display_tools(tools: Sequence, as_json: bool) -> None:
    payloads = [_tool_payload(tool) for tool in tools]
    if as_json:
        emit_json(payloads)
        return
    table(
        ["Name", "Version", "Source", "Category", "Description"],
        (
            (
                item["name"],
                item["version"],
                item["source"],
                item["category"],
                item["description"],
            )
            for item in payloads
        ),
    )


def _tool_payload(tool) -> dict[str, object]:
    if isinstance(tool, ArchTool):
        value = tool.to_dict()
        return {
            **value,
            "source": f"Arch/{tool.repository}",
            "category": ", ".join(tool.categories),
        }
    return {
        **tool.to_dict(),
        "source": "BlackArch",
    }


def _boolean_filter(value: bool | None) -> str:
    return "unknown" if value is None else "yes" if value else "no"

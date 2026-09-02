from __future__ import annotations

import os
import subprocess
from pathlib import Path

FETCH_INSTRUCTION = (
    "The historical v0.6.0 source commit is unavailable. "
    "Fetch complete Git history before running this test "
    "(for example: git fetch --unshallow)."
)


class HistoricalTreeUnavailable(RuntimeError):
    pass


def _offline_git(repository: Path, *args: str, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["GIT_NO_LAZY_FETCH"] = "1"
    return subprocess.run(
        ["git", *args],
        cwd=repository,
        input=input_text,
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )


def preflight_tree(repository: Path, revision: str) -> str:
    resolved = _offline_git(repository, "rev-parse", "--verify", f"{revision}^{{tree}}")
    if resolved.returncode != 0:
        raise HistoricalTreeUnavailable(FETCH_INSTRUCTION)
    tree = resolved.stdout.strip()
    listing = _offline_git(repository, "ls-tree", "-r", "-t", "-z", "--full-tree", tree)
    if listing.returncode != 0:
        raise HistoricalTreeUnavailable(FETCH_INSTRUCTION)

    object_ids = {tree}
    for record in listing.stdout.rstrip("\0").split("\0"):
        if record:
            metadata, _path = record.split("\t", 1)
            _mode, _object_type, object_id = metadata.split()
            object_ids.add(object_id)
    checked = _offline_git(
        repository,
        "cat-file",
        "--batch-check",
        input_text="\n".join(sorted(object_ids)) + "\n",
    )
    if checked.returncode != 0 or any(
        line.endswith(" missing") for line in checked.stdout.splitlines()
    ):
        raise HistoricalTreeUnavailable(FETCH_INSTRUCTION)
    return tree

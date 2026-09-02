from __future__ import annotations

import subprocess
import tarfile
from pathlib import Path

import pytest

from scripts import build_source_archive as source_archive


def _git(repository: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _fixture_tree(repository: Path, source: str) -> str:
    source_path = repository / "src" / "tool.py"
    source_path.write_text(source, encoding="utf-8")
    _git(repository, "add", ".")
    _git(repository, "update-index", "--chmod=+x", "src/tool.py")
    return _git(repository, "write-tree")


def test_source_archive_builder_is_reproducible_for_changed_fixture_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = tmp_path / "fixture-repository"
    repository.mkdir()
    _git(repository, "init")
    (repository / "src").mkdir()
    (repository / "docs").mkdir()
    (repository / "docs" / "café.txt").write_text("naïve\n", encoding="utf-8")
    (repository / "tests").mkdir()
    (repository / "tests" / "not-shipped.py").write_text(
        "raise AssertionError('not release source')\n",
        encoding="utf-8",
    )
    first_tree = _fixture_tree(repository, "print('one')\n")
    monkeypatch.setattr(source_archive, "ROOT", repository)

    first = tmp_path / "first.tar.gz"
    second = tmp_path / "second.tar.gz"
    for output in (first, second):
        source_archive.build_source_archive(
            first_tree,
            output,
            prefix="fixture/",
            mtime=1_786_147_200,
        )

    assert first.read_bytes() == second.read_bytes()
    with tarfile.open(first, "r:gz") as archive:
        assert archive.extractfile("fixture/src/tool.py").read() == b"print('one')\n"
        assert archive.getmember("fixture/src/tool.py").mode == 0o755
        assert archive.extractfile("fixture/docs/café.txt").read() == "naïve\n".encode()
        assert "fixture/tests/not-shipped.py" not in archive.getnames()

    changed_tree = _fixture_tree(repository, "print('two')\n")
    changed = tmp_path / "changed.tar.gz"
    source_archive.build_source_archive(
        changed_tree,
        changed,
        prefix="fixture/",
        mtime=1_786_147_200,
    )

    assert first.read_bytes() != changed.read_bytes()
    with tarfile.open(changed, "r:gz") as archive:
        assert archive.extractfile("fixture/src/tool.py").read() == b"print('two')\n"

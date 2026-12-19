from __future__ import annotations

import hashlib
import re
import subprocess
import sys
from pathlib import Path

from archive_test_support import preflight_tree

from scripts.render_binary_aur import render_binary_aur_metadata

ROOT = Path(__file__).resolve().parents[1]


def _text(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_all_version_surfaces_are_060() -> None:
    expected = "0.6.0"
    assert f'version = "{expected}"' in _text("pyproject.toml")
    assert f'__version__ = "{expected}"' in _text("src/blackforge/__init__.py")
    assert f"blackforge_release_version='{expected}'" in _text("install.sh")
    for relative in (
        "packaging/arch/PKGBUILD",
        "packaging/aur/blackforge/PKGBUILD",
        "packaging/aur/blackforge-bin/PKGBUILD",
    ):
        assert re.search(rf"(?m)^pkgver={re.escape(expected)}$", _text(relative))
    for relative in (
        "packaging/aur/blackforge/.SRCINFO",
        "packaging/aur/blackforge-bin/.SRCINFO",
    ):
        assert f"pkgver = {expected}" in _text(relative)


def test_release_requires_v06_safety_and_catalog_gates() -> None:
    workflow = _text(".github/workflows/release.yml")
    for required in (
        "  catalog-freshness:",
        "  native-first-run:",
        "  native-transaction-safety:",
        "scripts/update_arch_catalog.py --check --verify-live",
        "scripts/check_transaction_safety.py",
        "systemd-tmpfiles --create",
        "tests/test_v06_tui_journey.py",
    ):
        assert required in workflow


def test_publish_depends_on_fail_closed_live_catalog_freshness() -> None:
    workflow = _text(".github/workflows/release.yml")
    freshness = workflow.split("  catalog-freshness:", 1)[1].split(
        "\n  native-first-run:", 1
    )[0]
    assert "--verify-live" in freshness
    assert "continue-on-error" not in freshness
    publish = workflow.split("  publish:", 1)[1]
    assert re.search(
        r"needs:\s*\[[^\]]*catalog-freshness[^\]]*native-first-run"
        r"[^\]]*native-transaction-safety[^\]]*bundle[^\]]*\]",
        publish,
    )


def test_release_only_accepts_new_explicit_version_tag_pushes() -> None:
    workflow = _text(".github/workflows/release.yml")
    events = workflow.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    assert events.split() == ["push:", "tags:", "-", '"v[0-9]+.[0-9]+.[0-9]+"']
    prepare = workflow.split("\n  prepare:", 1)[1].split("\n  catalog-freshness:", 1)[0]
    assert "github.event.created" in prepare and "!github.event.deleted" in prepare
    assert '"$GITHUB_REF_TYPE" != "tag"' in prepare
    assert '"$GITHUB_REF_NAME" != "$tag"' in prepare


def test_linux_and_aur_installers_provision_the_shared_state_lock() -> None:
    installer = _text("install.sh")
    source_recipe = _text("packaging/aur/blackforge/PKGBUILD")
    rule = _text("packaging/systemd/blackforge.tmpfiles")
    assert "sudo systemd-tmpfiles --create" in installer
    assert "packaging/systemd/blackforge.tmpfiles" in installer
    assert "packaging/systemd/blackforge.tmpfiles" in source_recipe
    assert "usr/lib/tmpfiles.d/blackforge.conf" in source_recipe
    assert "d /run/lock/blackforge 1777 root root -" in rule
    assert "f /run/lock/blackforge/transaction.lock 0666 root root -" in rule


def test_source_recipes_bind_the_exact_v060_archive() -> None:
    expected = "eaca15281cfd0dc7424534cccc8bb3d1ae16a06261e935bf2de7eca64aea7010"
    for relative in (
        "packaging/arch/PKGBUILD",
        "packaging/aur/blackforge/PKGBUILD",
        "packaging/aur/blackforge/.SRCINFO",
    ):
        assert expected in _text(relative)


def test_binary_recipe_binds_the_ci_built_native_package() -> None:
    expected = "58e9c0a0bca75edf9a7e410f23dc3fb86698ec20cf661b100df5f18319faea9f"
    assert expected in _text("packaging/aur/blackforge-bin/PKGBUILD")
    assert expected in _text("packaging/aur/blackforge-bin/.SRCINFO")


def test_release_renders_binary_aur_metadata_from_the_native_asset(
    tmp_path: Path,
) -> None:
    package = tmp_path / "blackforge-0.6.0-1-any.pkg.tar.zst"
    package.write_bytes(b"native-package")
    digest = hashlib.sha256(package.read_bytes()).hexdigest()

    pkgbuild, srcinfo = render_binary_aur_metadata(
        package,
        "sha256sums=('" + "0" * 64 + "')\n",
        "\tsha256sums = " + "0" * 64 + "\n",
    )

    assert f"sha256sums=('{digest}')" in pkgbuild
    assert f"\tsha256sums = {digest}" in srcinfo


def test_publication_is_the_only_write_job_and_has_no_shell_mutation_path() -> None:
    workflow = _text(".github/workflows/release.yml")
    assert "scripts/render_binary_aur.py" in workflow
    before, publish = workflow.split("\n  publish:", 1)
    assert "contents: write" not in before
    assert "contents: write" in publish
    assert "gh release" not in workflow
    assert "gh api" not in workflow
    assert "--clobber" not in workflow


def test_release_first_run_uses_the_checkout_source_tree() -> None:
    workflow = _text(".github/workflows/release.yml")
    section = workflow.split("  native-first-run:", 1)[1].split(
        "\n  native-transaction-safety:", 1
    )[0]
    assert "PYTHONPATH=src python -m pytest" in section


def test_v060_source_archive_remains_checksum_bound(tmp_path: Path) -> None:
    release_commit = "99c31b3649361ee119165e84565d4d24dfcf1b44"
    tree = preflight_tree(ROOT, release_commit)
    archive = tmp_path / "blackforge_cli-0.6.0.tar.gz"
    subprocess.run(
        [
            sys.executable,
            "scripts/build_source_archive.py",
            "--tree",
            tree,
            "--prefix",
            "blackforge_cli-0.6.0/",
            "--mtime",
            "1786147200",
            "--output",
            str(archive),
        ],
        cwd=ROOT,
        check=True,
    )

    assert hashlib.sha256(archive.read_bytes()).hexdigest() == (
        "eaca15281cfd0dc7424534cccc8bb3d1ae16a06261e935bf2de7eca64aea7010"
    )


def test_workflows_use_the_deterministic_source_archive_builder() -> None:
    for relative in (".github/workflows/ci.yml", ".github/workflows/release.yml"):
        workflow = _text(relative)
        assert "python scripts/build_source_archive.py" in workflow
        assert "git archive" not in workflow


def test_release_builders_are_executable_in_git() -> None:
    for relative in (
        "scripts/build_source_archive.py",
        "scripts/render_binary_aur.py",
    ):
        stage = subprocess.check_output(
            ["git", "ls-files", "--stage", relative],
            cwd=ROOT,
            text=True,
        )
        assert stage.startswith("100755 ")

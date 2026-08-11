from __future__ import annotations

import re
from pathlib import Path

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


def test_release_creates_an_annotated_tag_for_the_verified_commit() -> None:
    workflow = _text(".github/workflows/release.yml")
    publish = workflow.split("  publish:", 1)[1]
    assert 'git/tags"' in publish
    assert '-f type="commit"' in publish
    assert '-f message="BlackForge ${RELEASE_TAG#v}"' in publish
    assert 'ref="refs/tags/$RELEASE_TAG"' in publish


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
    expected = "a7527e203ea60105cdac3ef1ea51d1ca39d0dd23eeada379ea18208028c72f32"
    for relative in (
        "packaging/arch/PKGBUILD",
        "packaging/aur/blackforge/PKGBUILD",
        "packaging/aur/blackforge/.SRCINFO",
    ):
        assert expected in _text(relative)


def test_release_first_run_uses_the_checkout_source_tree() -> None:
    workflow = _text(".github/workflows/release.yml")
    section = workflow.split("  native-first-run:", 1)[1].split(
        "\n  native-transaction-safety:", 1
    )[0]
    assert "PYTHONPATH=src python -m pytest" in section


def test_source_archive_uses_gits_cross_platform_gzip_writer() -> None:
    for relative in (".github/workflows/ci.yml", ".github/workflows/release.yml"):
        workflow = _text(relative)
        assert " archive \\" in workflow
        assert "--format=tar.gz" in workflow
        assert "--output=" in workflow
        assert "| gzip -n" not in workflow

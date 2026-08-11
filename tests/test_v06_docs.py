from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
V06_ARCH_ADDITIONS = (
    "apparmor",
    "audit",
    "cargo-audit",
    "clamav",
    "gitleaks",
    "lynis",
    "trivy",
)


def _text(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_v06_docs_lead_with_install_center_and_primary_commands() -> None:
    readme = _text("README.md")
    commands = _text("docs/COMMANDS.md")
    release = _text("docs/releases/v0.6.0.md")
    for value in (readme, commands, release):
        assert "Install Center" in value
        assert "AUR" in value and "metadata-only" in value
        assert "@johnnypatty" in value
    assert "v0.5 compatibility" in commands
    for command in (
        "setup", "search", "show", "install", "remove", "update", "status",
        "workspace", "history", "tui",
    ):
        assert f"`{command}`" in commands


def test_release_notes_name_exactly_the_seven_reviewed_additions() -> None:
    release = _text("docs/releases/v0.6.0.md")
    for name in V06_ARCH_ADDITIONS:
        assert f"`{name}`" in release
    assert "17" in release


def test_workspace_migration_and_evidence_boundaries_are_documented() -> None:
    values = "\n".join(
        _text(path)
        for path in (
            "README.md",
            "docs/COMMANDS.md",
            "docs/HEALTH-MODEL.md",
            "SECURITY.md",
        )
    )
    assert "workspace migrate" in values
    for layer in ("metadata", "download", "installation", "file", "runtime"):
        assert layer in values.casefold()
    assert "Plan v2" in values
    assert "transaction.lock" in values


def test_site_and_man_page_identify_v06_and_the_install_center() -> None:
    for path in ("site/index.html", "site/wiki/index.html", "docs/blackforge.1"):
        value = _text(path)
        assert "0.6" in value
        assert "Install Center" in value
    assert "BlackForge 0.5" not in _text("site/index.html")

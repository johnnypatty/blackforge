from __future__ import annotations

import pytest

from blackforge.completion import COMMANDS, LEGACY_COMMANDS, PRIMARY_COMMANDS, script


@pytest.mark.parametrize("shell", ["bash", "zsh", "fish"])
def test_completion_scripts_reference_blackforge(shell: str) -> None:
    value = script(shell)
    assert "blackforge" in value
    assert "install" in value
    assert "workspace" in value


def test_unknown_completion_shell() -> None:
    with pytest.raises(ValueError):
        script("powershell")


def test_completion_commands_derive_from_the_v06_registry() -> None:
    assert PRIMARY_COMMANDS == (
        "setup", "search", "show", "install", "remove", "update", "status",
        "workspace", "history", "tui",
    )
    # All 44 v0.5 roots remain, plus the new goal-oriented ``update`` root.
    assert len({*PRIMARY_COMMANDS, *LEGACY_COMMANDS}) == 45
    assert tuple(COMMANDS.split())[: len(PRIMARY_COMMANDS)] == PRIMARY_COMMANDS
    for shell in ("bash", "zsh", "fish"):
        value = script(shell)
        assert "legacy" in value

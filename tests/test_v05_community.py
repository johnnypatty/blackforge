from __future__ import annotations

import json
from pathlib import Path

import pytest

from blackforge import cli
from blackforge.community import (
    CommunityPresetError,
    bundled_community_presets,
    compare_community_presets,
    preset_digest,
    read_community_preset,
    resolve_community_operand,
    resolve_community_preset,
)


def _preset_v2_value() -> dict[str, object]:
    return {
        "schema_version": 2,
        "id": "test-preset",
        "version": "1.2.3",
        "name": "Test preset",
        "description": "A test-only reviewed package set.",
        "authors": ["@johnnypatty"],
        "tags": ["defensive"],
        "packages": ["arch:extra/nmap"],
        "license": "CC0-1.0",
        "reviewed": True,
        "compatibility": {
            "minimum_blackforge": "0.5.0",
            "platform": "arch-linux",
        },
        "review": {
            "reviewer": "@johnnypatty",
            "reviewed_at": "2026-08-08",
            "source": "https://github.com/johnnypatty/blackforge/pull/6",
        },
    }


def test_preset_v2_integrity_is_canonical_and_tamper_evident(tmp_path: Path) -> None:
    value = _preset_v2_value()
    value["integrity"] = {"sha256": preset_digest(value)}
    path = tmp_path / "preset.json"
    path.write_text(json.dumps(value, indent=2), encoding="utf-8")
    assert read_community_preset(path).version == "1.2.3"
    value["packages"] = ["arch:extra/nmap", "blackarch:amass"]
    path.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(CommunityPresetError, match="integrity"):
        read_community_preset(path)


def test_preset_v2_rejects_invalid_version_and_platform(tmp_path: Path) -> None:
    value = _preset_v2_value()
    value["version"] = "next"
    value["compatibility"] = {
        "minimum_blackforge": "0.5.0",
        "platform": "windows",
    }
    value["integrity"] = {"sha256": preset_digest(value)}
    path = tmp_path / "preset.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(CommunityPresetError, match="version|platform"):
        read_community_preset(path)


def test_preset_v2_rejects_future_blackforge_requirement(tmp_path: Path) -> None:
    value = _preset_v2_value()
    value["compatibility"] = {
        "minimum_blackforge": "99.0.0",
        "platform": "arch-linux",
    }
    value["integrity"] = {"sha256": preset_digest(value)}
    path = tmp_path / "future.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(CommunityPresetError, match="requires BlackForge"):
        read_community_preset(path)


def test_local_v1_preset_remains_readable_but_not_release_reviewed(
    tmp_path: Path,
) -> None:
    value = {
        "schema_version": 1,
        "id": "legacy-preset",
        "name": "Legacy preset",
        "description": "Compatibility fixture.",
        "authors": ["@johnnypatty"],
        "tags": ["defensive"],
        "packages": ["arch:extra/nmap"],
        "license": "CC0-1.0",
        "reviewed": False,
    }
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    assert read_community_preset(path).schema_version == 1
    with pytest.raises(CommunityPresetError, match="schema 2|release"):
        read_community_preset(path, require_reviewed=True)


def test_bundled_presets_are_v2_reviewed_and_compatible() -> None:
    presets = bundled_community_presets()
    assert all(preset.schema_version == 2 and preset.reviewed for preset in presets)
    assert all(preset.compatibility.platform == "arch-linux" for preset in presets)
    assert all(preset.integrity_sha256 for preset in presets)


def test_compare_presets_reports_stable_source_qualified_sets() -> None:
    left = resolve_community_preset("network-observation")
    right = resolve_community_preset("defensive-web-audit")
    result = compare_community_presets(left, right)
    assert result["shared"] == ["arch:extra/nmap", "blackarch:amass"]
    assert result["only_left"] == [
        "arch:extra/tcpdump",
        "arch:extra/wireshark-cli",
    ]
    assert result["only_right"] == ["blackarch:httpx", "blackarch:nuclei"]
    assert result["left"] == {"id": "network-observation", "version": "1.0.0"}


def test_resolve_community_operand_accepts_valid_local_path(tmp_path: Path) -> None:
    value = _preset_v2_value()
    value["integrity"] = {"sha256": preset_digest(value)}
    path = tmp_path / "local.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    assert resolve_community_operand(str(path)).id == "test-preset"


def test_cli_community_compare_is_read_only(
    monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setattr(
        cli.PacmanBackend,
        "install",
        lambda *_args, **_kwargs: pytest.fail("comparison installed packages"),
    )
    assert (
        cli.run(
            [
                "--json",
                "community",
                "compare",
                "network-observation",
                "defensive-web-audit",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["shared"]

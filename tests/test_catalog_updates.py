from __future__ import annotations

import json
from pathlib import Path

import pytest

from blackforge import cli
from blackforge.catalog import Catalog, CatalogError
from blackforge.commands import context as context_commands
from blackforge.commands import package_support as package_support_commands
from blackforge.commands import update as update_commands
from blackforge.models import Tool


def _catalog(*, count: int = 2500, fetched_at: str = "2026-09-01T00:00:00+00:00") -> Catalog:
    return Catalog(
        tools=[
            Tool(
                name=f"tool-{index}",
                version="1",
                description=f"tool {index}",
                category="blackarch-misc",
                website="https://example.test/tool",
            )
            for index in range(count)
        ],
        source="https://www.blackarch.org/tools.html",
        fetched_at=fetched_at,
        source_sha256="a" * 64,
    )


def _changed_catalog() -> Catalog:
    catalog = _catalog(fetched_at="2026-09-02T00:00:00+00:00")
    catalog.tools.pop(0)
    catalog.tools.append(
        Tool(
            name="new-tool",
            version="2",
            description="new tool",
            category="blackarch-misc",
            website="https://example.test/new-tool",
        )
    )
    return catalog


def _exceptional_shrink_catalog() -> Catalog:
    catalog = _catalog(fetched_at="2026-09-02T00:00:00+00:00")
    catalog.tools = catalog.tools[100:]
    catalog.tools.extend(
        Tool(
            name=f"replacement-{index}",
            version="1",
            description=f"replacement {index}",
            category="blackarch-misc",
            website="https://example.test/replacement",
        )
        for index in range(100)
    )
    return catalog


@pytest.mark.parametrize(
    "argv",
    (
        ("update", "catalog"),
        ("sync",),
        ("update-catalog",),
    ),
)
def test_refresh_spellings_write_guarded_snapshot_and_json_report(
    argv: tuple[str, ...], tmp_path: Path, monkeypatch, capsys
) -> None:
    destination = tmp_path / "cache" / "tools.json"
    previous = _catalog()
    destination.parent.mkdir()
    destination.write_text(json.dumps(previous.to_dict()), encoding="utf-8")
    monkeypatch.setattr(update_commands, "download_catalog", lambda _url: _changed_catalog())

    assert cli.run([*argv, "--output", str(destination), "--json"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["path"] == str(destination)
    assert payload["tools"] == 2500
    assert payload["source"] == "https://www.blackarch.org/tools.html"
    assert payload["saved"] is True
    assert payload["reconciliation"]["counts"] == {
        "previous": 2500,
        "candidate": 2500,
        "added": 1,
        "removed": 1,
        "changed": 0,
    }
    assert Catalog.read(destination).retirement_history[0]["name"] == "tool-0"


def test_refresh_read_only_modes_do_not_create_destination_or_parent(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    destination = tmp_path / "missing" / "tools.json"
    monkeypatch.setattr(update_commands, "download_catalog", lambda _url: _changed_catalog())
    monkeypatch.setattr(context_commands, "load_catalog", lambda _path: _catalog())

    assert cli.run(["update", "catalog", "--dry-run", "--output", str(destination), "--json"]) == 0
    dry_run_payload = json.loads(capsys.readouterr().out)
    assert dry_run_payload["saved"] is False
    assert not destination.parent.exists()

    assert cli.run(["sync", "--diff", "--output", str(destination), "--json"]) == 0
    diff_payload = json.loads(capsys.readouterr().out)
    assert diff_payload["reconciliation"]["removed"][0]["name"] == "tool-0"
    assert not destination.parent.exists()

    assert cli.run(["update-catalog", "--check", "--output", str(destination), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["saved"] is False
    assert not destination.parent.exists()


def test_refresh_check_returns_zero_when_catalog_has_no_drift(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    destination = tmp_path / "missing" / "tools.json"
    monkeypatch.setattr(update_commands, "download_catalog", lambda _url: _catalog())
    monkeypatch.setattr(context_commands, "load_catalog", lambda _path: _catalog())

    assert cli.run(["sync", "--check", "--output", str(destination), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["reconciliation"]["counts"] == {
        "previous": 2500,
        "candidate": 2500,
        "added": 0,
        "removed": 0,
        "changed": 0,
    }
    assert not destination.parent.exists()


def test_refresh_rejects_unsafe_candidate_and_preserves_existing_bytes(
    tmp_path: Path, monkeypatch
) -> None:
    destination = tmp_path / "tools.json"
    destination.write_bytes(json.dumps(_catalog().to_dict()).encode("utf-8"))
    previous_bytes = destination.read_bytes()
    monkeypatch.setattr(update_commands, "download_catalog", lambda _url: _catalog(count=2499))

    with pytest.raises(CatalogError, match="Only 2499 rows"):
        cli.run(["update", "catalog", "--output", str(destination)])

    assert destination.read_bytes() == previous_bytes


def test_refresh_preserves_existing_bytes_when_download_parsing_fails(
    tmp_path: Path, monkeypatch
) -> None:
    destination = tmp_path / "tools.json"
    destination.write_bytes(json.dumps(_catalog().to_dict()).encode("utf-8"))
    previous_bytes = destination.read_bytes()
    monkeypatch.setattr(
        update_commands,
        "download_catalog",
        lambda _url: (_ for _ in ()).throw(CatalogError("catalog parsing failed")),
    )

    with pytest.raises(CatalogError, match="catalog parsing failed"):
        cli.run(["sync", "--output", str(destination)])

    assert destination.read_bytes() == previous_bytes


def test_refresh_requires_recorded_reason_for_exceptional_shrink(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    destination = tmp_path / "tools.json"
    destination.write_bytes(json.dumps(_catalog().to_dict()).encode("utf-8"))
    previous_bytes = destination.read_bytes()
    monkeypatch.setattr(update_commands, "download_catalog", lambda _url: _exceptional_shrink_catalog())

    with pytest.raises(CatalogError, match="2%"):
        cli.run(["update", "catalog", "--output", str(destination)])
    assert destination.read_bytes() == previous_bytes

    assert cli.run(
        [
            "update",
            "catalog",
            "--output",
            str(destination),
            "--approve-removals",
            "reviewed upstream retirement",
            "--json",
        ]
    ) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["approval_reason"] == "reviewed upstream retirement"
    assert Catalog.read(destination).approval_reason == "reviewed upstream retirement"


def test_refresh_rejects_approval_reason_without_exceptional_shrink(tmp_path: Path) -> None:
    from blackforge import catalog_updates

    with pytest.raises(CatalogError, match="exceptional shrink"):
        catalog_updates.refresh_catalog(
            _catalog(),
            _changed_catalog(),
            tmp_path / "tools.json",
            approval_reason="unneeded approval",
        )


def test_refresh_rejects_blank_approval_reason_without_creating_destination(
    tmp_path: Path,
) -> None:
    from blackforge import catalog_updates

    destination = tmp_path / "missing" / "tools.json"
    with pytest.raises(CatalogError, match="non-empty"):
        catalog_updates.refresh_catalog(
            _catalog(), _changed_catalog(), destination, approval_reason=" "
        )
    assert not destination.parent.exists()


def test_refresh_rejects_diff_and_check_together(capsys) -> None:
    assert cli.run(["sync", "--diff", "--check", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["kind"] == "usage"


def test_refresh_rejects_corrupt_selected_destination_instead_of_hiding_it(
    tmp_path: Path, monkeypatch
) -> None:
    destination = tmp_path / "tools.json"
    destination.write_text("not catalog json", encoding="utf-8")
    monkeypatch.setattr(update_commands, "download_catalog", lambda _url: _catalog())

    with pytest.raises(CatalogError, match="Unable to read catalog"):
        cli.run(["sync", "--output", str(destination)])


def test_refresh_rejects_storage_failure_without_replacing_existing_bytes(
    tmp_path: Path, monkeypatch
) -> None:
    from blackforge import catalog_updates

    destination = tmp_path / "tools.json"
    destination.write_bytes(json.dumps(_catalog().to_dict()).encode("utf-8"))
    previous_bytes = destination.read_bytes()
    monkeypatch.setattr(update_commands, "download_catalog", lambda _url: _changed_catalog())
    monkeypatch.setattr(
        catalog_updates,
        "atomic_write_json_durable",
        lambda *_args: (_ for _ in ()).throw(OSError("disk full")),
    )

    with pytest.raises(CatalogError, match="Unable to save catalog"):
        cli.run(["sync", "--output", str(destination)])

    assert destination.read_bytes() == previous_bytes


@pytest.mark.parametrize("command", ("show", "info"))
def test_show_retired_blackarch_tool_is_explicitly_non_installable(
    command: str, monkeypatch, capsys
) -> None:
    previous = _catalog()
    retired = _changed_catalog()
    from blackforge.catalog_reconcile import prepare_catalog_update

    catalog = prepare_catalog_update(previous, retired)
    monkeypatch.setattr(context_commands, "load_catalog", lambda _path: catalog)

    assert cli.run([command, "tool-0", "--json"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["catalog_status"] == "retired"
    assert payload["installable"] is False
    assert payload["retired_at"] == "2026-09-02T00:00:00+00:00"
    assert payload["last_seen_at"] == "2026-09-01T00:00:00+00:00"


def test_removal_keeps_a_retired_installed_identity_subject_to_name_validation() -> None:
    from blackforge.catalog_reconcile import prepare_catalog_update

    catalog = prepare_catalog_update(_catalog(), _changed_catalog())

    assert package_support_commands._resolve_removal_names(catalog, ["tool-0"]) == ["tool-0"]

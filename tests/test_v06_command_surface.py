from __future__ import annotations

import json

import pytest

from blackforge import cli
from blackforge.commands import (
    ALL_MUTATING_ROUTES,
    LEGACY_ROUTE_DESTINATIONS,
    PRIMARY_COMMAND_SPECS,
)
from blackforge.commands import install as install_commands

PRIMARY = (
    "setup",
    "search",
    "show",
    "install",
    "remove",
    "update",
    "status",
    "workspace",
    "history",
    "tui",
)
V05_ROOT_COMMANDS = {
    "help", "version", "setup", "sync", "update-catalog", "list", "names",
    "search", "show", "info", "categories", "doctor", "status", "check",
    "install", "get", "add", "remove", "rm", "uninstall", "upgrade", "repo",
    "profile", "export", "completion", "interactive", "tui", "plan", "history",
    "resume", "mirror", "updates", "self-update", "env", "maintenance",
    "collection", "audit", "lock", "snapshot", "community", "aur", "dashboard",
    "integration", "workspace",
}
V05_SAME_NAME_COMPAT_CASES = (
    ("setup-sha", ("setup", "--strap-sha256", "a" * 64)),
    ("sync", ("sync", "--url", "https://example.test/tools.html", "--output", "tools.json")),
    (
        "update-catalog",
        ("update-catalog", "--url", "https://example.test/tools.html", "--output", "tools.json"),
    ),
    ("search-terms", ("search", "web", "scanner", "--source", "arch", "--limit", "25")),
    ("show", ("show", "arch:nmap")),
    ("install-category", ("install", "--category", "scanner")),
    ("install-profile", ("install", "--profile", "web", "--retries", "3")),
    ("install-setup", ("install", "--setup-repo", "--snapshot", "amass")),
    ("remove", ("remove", "--purge", "amass")),
    ("status-all", ("status", "--all", "--executables", "--remote")),
    ("status-db", ("status", "amass", "--repo-db", "blackarch.db", "--output", "audit.json")),
    ("workspace-create", ("workspace", "create", "lab", "amass")),
    ("workspace-show", ("workspace", "show", "lab")),
    ("workspace-plan", ("workspace", "plan", "lab")),
    ("workspace-verify", ("workspace", "verify", "lab")),
    ("workspace-apply", ("workspace", "apply", "lab", "--apply")),
    ("history-list", ("history", "list")),
    ("history-show", ("history", "show", "transaction-id")),
    ("history-undo", ("history", "undo", "transaction-id")),
    ("tui", ("tui",)),
)


def _root_choices() -> set[str]:
    parser = cli._parser()
    action = next(
        value
        for value in parser._actions
        if isinstance(value, cli.argparse._SubParsersAction)
    )
    return set(action.choices)


def test_primary_and_legacy_registries_cover_every_v05_root_command():
    primary = {spec.name for spec in PRIMARY_COMMAND_SPECS}
    aliases = set(LEGACY_ROUTE_DESTINATIONS)
    assert (primary & V05_ROOT_COMMANDS) | aliases == V05_ROOT_COMMANDS
    assert aliases.isdisjoint(primary)
    assert _root_choices() == V05_ROOT_COMMANDS | {"update", "system", "compatibility", "passport"}


@pytest.mark.parametrize(("case_id", "argv"), V05_SAME_NAME_COMPAT_CASES)
def test_same_name_v05_grammar_still_parses_without_loss(case_id, argv):
    parsed = cli._parser().parse_args(cli._normalize_global_options(argv))
    assert parsed.command == argv[0], case_id


def test_v05_update_catalog_grammar_still_parses_without_loss():
    parsed = cli._parser().parse_args(
        cli._normalize_global_options(
            ("update", "catalog", "--url", "https://example.test/tools.html", "--output", "tools.json")
        )
    )
    assert parsed.command == "update"
    assert parsed.update_command == "catalog"


def test_mutating_route_registry_is_deterministic_and_complete():
    assert ALL_MUTATING_ROUTES == tuple(sorted(set(ALL_MUTATING_ROUTES)))
    assert ("install", "arch:extra/nmap") in ALL_MUTATING_ROUTES
    assert ("remove", "arch:extra/nmap") in ALL_MUTATING_ROUTES
    assert ("update", "repositories") in ALL_MUTATING_ROUTES
    assert ("workspace", "apply", "lab") in ALL_MUTATING_ROUTES


def test_root_help_lists_exactly_ten_primary_commands(capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.run(["--help"])
    assert stopped.value.code == 0
    text = capsys.readouterr().out

    assert all(f"  {name}" in text for name in PRIMARY)
    assert all(
        f"  {name}" not in text
        for name in ("doctor", "repo", "plan", "upgrade", "community")
    )
    assert max(map(len, text.splitlines())) <= 80
    assert len(text.splitlines()) <= 24


@pytest.mark.parametrize("command", PRIMARY)
def test_every_primary_command_has_help(command, capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.run([command, "--help"])
    assert stopped.value.code == 0
    text = capsys.readouterr().out
    assert f"usage: blackforge {command}" in text


def test_primary_install_accepts_digest_bound_safety_options():
    args = cli._parser().parse_args(
        [
            "install",
            "arch:extra/nmap",
            "--stage-downloads",
            "--snapshot-policy",
            "required",
        ]
    )

    assert args.stage_downloads is True
    assert args.snapshot_policy == "required"


def test_global_no_color_works_after_the_command():
    args = cli._parser().parse_args(
        cli._normalize_global_options(["search", "nmap", "--no-color"])
    )
    assert args.no_color is True


@pytest.mark.parametrize(
    "argv",
    (
        ["--json", "not-a-command"],
        ["update", "not-a-scope", "--json"],
        ["show", "--json"],
    ),
)
def test_json_syntax_errors_are_one_object_without_argparse_prose(
    argv, capsys
):
    assert cli.run(argv) == 2
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["error"]["kind"] == "usage"
    assert payload["error"]["exit_code"] == 2
    assert "Traceback" not in captured.err


def test_primary_install_reaches_the_digest_bound_executor_once(monkeypatch):
    calls: list[tuple[str, tuple[str, ...]]] = []

    class Backend:
        supported = True
        repo_enabled = True

        def __init__(self, **_kwargs):
            pass

        def configure_reference_resolver(self, _resolver):
            return None

        resolve_references = operation_targets = plan_evidence = lambda *args, **kwargs: ()
        state_fingerprint = require_signature_policy = lambda *args, **kwargs: {}
        transaction_argv = apply_transaction = lambda *args, **kwargs: ()

    monkeypatch.setattr(cli, "PacmanBackend", Backend)
    monkeypatch.setattr(
        install_commands,
        "_execute_primary_plan",
        lambda operation, references, *_args, **_kwargs: calls.append(
            (operation, tuple(references))
        )
        or 0,
    )
    monkeypatch.setattr(
        install_commands,
        "_recorded_package_operation",
        lambda *_args, **_kwargs: pytest.fail("legacy mutation path used"),
    )

    assert cli.run(["--yes", "install", "arch:extra/nmap"]) == 0
    assert calls == [("install", ("arch:extra/nmap",))]

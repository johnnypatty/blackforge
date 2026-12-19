from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_app_state import FIRST, SECOND, app_paths, make_selection

from blackforge import app_state, cli, commands
from blackforge.commands import update

FIXTURES = Path(__file__).parent / "fixtures" / "command_contracts.json"
CASES = json.loads(FIXTURES.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def parser():
    return cli._parser()


@pytest.mark.parametrize("case", CASES, ids=lambda case: " ".join(case["argv"]))
def test_existing_command_contract(case, parser):
    parsed = parser.parse_args(cli._normalize_global_options(case["argv"]))
    assert {
        key: value.as_posix() if isinstance(value, Path) else value
        for key, value in vars(parsed).items()
    } == case["namespace"]


def test_registry_parser_handles_the_real_install_grammar():
    parser = commands.build_primary_parser()
    args = parser.parse_args(["get", "arch:extra/nmap", "--retries", "2"])
    assert args.names == ["arch:extra/nmap"]
    assert args.retries == 2


def test_no_command_shows_safe_first_steps(monkeypatch, capsys):
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    assert cli.run([]) == 0
    output = capsys.readouterr().out
    for example in (
        "blackforge search",
        "blackforge setup check",
        "blackforge --dry-run install",
    ):
        assert example in output


def test_read_only_can_follow_command_and_blocks_write(capsys, tmp_path):
    destination = tmp_path / "out.json"
    assert cli.run(["export", str(destination), "--read-only", "--json"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"]["kind"] == "usage"
    assert "unrecognized arguments" not in payload["error"]["message"]
    assert not destination.exists()


@pytest.mark.parametrize("argv", [["self-update"], ["update", "app"]])
def test_rollback_preview_preempts_confirmation_and_apply(argv, parser):
    args = parser.parse_args(
        cli._normalize_global_options([*argv, "--yes", "--dry-run", "--rollback"])
    )
    assert args.rollback and not args.apply
    for flag in ("--apply", "--check"):
        with pytest.raises(commands.CliUsageError):
            parser.parse_args([*argv, "--rollback", flag])


@pytest.mark.parametrize(
    ("argv", "cancelled"), [(["self-update"], 1), (["update", "app"], 0)]
)
def test_rollback_routes_preview_cancel_then_select_previous(
    argv, cancelled, tmp_path, monkeypatch, capsys
):
    paths = app_paths(tmp_path)
    make_selection(paths)
    make_selection(paths, SECOND, FIRST)
    monkeypatch.setattr(app_state, "user_app_paths", lambda: paths)
    monkeypatch.setattr(app_state, "require_running_app", lambda _paths: None)
    monkeypatch.setattr(
        cli, "PacmanBackend", lambda **kw: pytest.fail("unnecessary backend")
    )
    monkeypatch.setattr(update, "check_latest", lambda: pytest.fail("network access"))

    def files():
        return {p: p.read_bytes() if p.is_file() else None for p in tmp_path.rglob("*")}

    before = files()
    assert cli.run([*argv, "--rollback", "--dry-run", "--yes", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["operation"] == "rollback"
    assert plan["from_selection"] == SECOND
    assert plan["to_selection"] == FIRST
    assert files() == before

    monkeypatch.setattr(update, "_confirm", lambda _prompt: False)
    assert cli.run([*argv, "--rollback"]) == cancelled
    capsys.readouterr()
    assert files() == before

    from test_app_generations import fake_run

    monkeypatch.setattr("blackforge.app_generations.subprocess.run", fake_run())
    assert cli.run([*argv, "--rollback", "--yes", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == plan
    assert app_state.inspect_selection(paths.root)["selection"] == FIRST


def test_registry_covers_all_parser_destinations(parser):
    choices = next(
        a.choices
        for a in parser._actions
        if isinstance(a, cli.argparse._SubParsersAction)
    )
    assert set(choices) == set(commands.ROUTES) | set(commands.portable.COMMANDS)
    for spec in commands.ROUTES.values():
        assert spec.handler.__module__.startswith("blackforge.commands.")
        assert spec.configure.__module__ == spec.handler.__module__

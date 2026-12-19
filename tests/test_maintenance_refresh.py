from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from scripts import update_maintenance

NOW = datetime(2026, 9, 5, 12, 0, tzinfo=timezone.utc)


def _tool(name: str, website: str) -> dict[str, str]:
    return {
        "name": name,
        "version": "1",
        "description": f"{name} test tool",
        "category": "blackarch-misc",
        "website": website,
    }


def _write_catalog(path: Path, tools: list[dict[str, str]]) -> None:
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "source": "test",
                "fetched_at": "2026-09-05T00:00:00+00:00",
                "source_sha256": "a" * 64,
                "tool_count": len(tools),
                "tools": tools,
            }
        ),
        encoding="utf-8",
    )


def _write_output(path: Path, records: dict[str, dict[str, object]]) -> None:
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "generated_at": "2026-01-01",
                "source": "test",
                "record_count": len(records),
                "records": records,
            }
        ),
        encoding="utf-8",
    )


def _github_result(owner: str, name: str, pushed_at: str) -> dict[str, object]:
    return {
        "nameWithOwner": f"{owner}/{name}",
        "url": f"https://github.com/{owner}/{name}",
        "pushedAt": pushed_at,
        "isArchived": False,
        "isDisabled": False,
    }


@pytest.mark.parametrize("successful,code", [(True, 0), (False, 1)])
def test_reviewed_partial_refresh_requires_success(tmp_path, monkeypatch, successful, code):
    catalog, output = tmp_path / "input.json", tmp_path / "output.json"
    _write_catalog(catalog, [_tool(n, f"https://github.com/example/{n}") for n in ("a", "b")])
    found = _github_result("example", "a", "2026-01-01T00:00:00Z")
    monkeypatch.setattr(update_maintenance, "query_batch", lambda *a, **k: {
        ("example", "a"): found if successful else None, ("example", "b"): None,
    })
    assert update_maintenance.main([
        "--catalog", str(catalog), "--output", str(output), "--allow-partial"
    ]) == code
    records = json.loads(output.read_text())["records"]
    assert records["b"]["checked_at"] is None
    assert records["b"]["observation_error"]
    assert bool(records["a"]["checked_at"]) == successful


def test_query_batch_bounds_retries_timeout_and_redacts_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    sleeps: list[int] = []

    def fail(*_args, **kwargs):
        calls.append(kwargs)
        return subprocess.CompletedProcess(
            [], 1, "", "Authorization: bearer ghp_super_secret_value"
        )

    monkeypatch.setattr(update_maintenance.subprocess, "run", fail)
    monkeypatch.setattr(update_maintenance.time, "sleep", sleeps.append)

    with pytest.raises(RuntimeError) as exc_info:
        update_maintenance.query_batch(
            [("example", "one")], gh="gh", retries=3, timeout=7
        )

    assert len(calls) == 3
    assert [call["timeout"] for call in calls] == [7, 7, 7]
    assert sleeps == [1, 2]
    assert "super_secret" not in str(exc_info.value)
    assert "[redacted]" in str(exc_info.value)


def test_token_authorization_secret_is_not_raised_or_persisted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "dummy_secret_keep_private"
    response = subprocess.CompletedProcess(
        [], 1, "", f"Authorization: token {secret}\nrequest rejected"
    )
    monkeypatch.setattr(
        update_maintenance.subprocess,
        "run",
        lambda *_args, **_kwargs: response,
    )
    with pytest.raises(RuntimeError) as exc_info:
        update_maintenance.query_batch([("example", "one")], gh="gh", retries=1)
    assert secret not in str(exc_info.value)

    catalog = tmp_path / "tools.json"
    output = tmp_path / "maintenance.json"
    _write_catalog(catalog, [_tool("one", "https://github.com/example/one")])
    _write_output(
        output,
        {
            "one": {
                "status": "current",
                "last_activity_at": "2025-01-01",
                "checked_at": "2026-01-01",
                "confidence": "high",
            }
        },
    )
    monkeypatch.setattr(update_maintenance, "utc_now", lambda: NOW)
    assert update_maintenance.main(
        ["--catalog", str(catalog), "--output", str(output), "--retries", "1"]
    ) == 1
    record = json.loads(output.read_text(encoding="utf-8"))["records"]["one"]
    assert secret not in record["observation_error"]
    assert "[redacted]" in record["observation_error"]
    assert record["checked_at"] == "2026-01-01"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("isArchived", "false"),
        ("isDisabled", "false"),
        ("pushedAt", False),
        ("url", 42),
        ("nameWithOwner", 42),
    ],
)
def test_malformed_repository_metadata_preserves_previous_success(
    field: str,
    value: object,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = tmp_path / "tools.json"
    output = tmp_path / "maintenance.json"
    _write_catalog(catalog, [_tool("one", "https://github.com/example/one")])
    _write_output(
        output,
        {
            "one": {
                "status": "current",
                "last_activity_at": "2025-01-01",
                "checked_at": "2026-01-01",
                "confidence": "high",
            }
        },
    )
    metadata = _github_result("example", "one", "2026-09-01T00:00:00Z")
    metadata[field] = value
    response = subprocess.CompletedProcess(
        [], 0, json.dumps({"data": {"r0": {"nodes": [metadata]}}}), ""
    )
    monkeypatch.setattr(
        update_maintenance.subprocess,
        "run",
        lambda *_args, **_kwargs: response,
    )
    monkeypatch.setattr(update_maintenance, "utc_now", lambda: NOW)

    assert update_maintenance.main(
        ["--catalog", str(catalog), "--output", str(output), "--retries", "1"]
    ) == 1
    record = json.loads(output.read_text(encoding="utf-8"))["records"]["one"]
    assert record["status"] == "current"
    assert record["last_activity_at"] == "2025-01-01"
    assert record["checked_at"] == "2026-01-01"
    assert record["last_attempt_at"] == "2026-09-05"
    assert record["observation_error"]


def test_query_batch_retries_malformed_responses_without_unbounded_sleep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = iter(
        [
            subprocess.CompletedProcess([], 0, "not-json", ""),
            subprocess.CompletedProcess([], 0, '{"data": []}', ""),
        ]
    )
    sleeps: list[int] = []
    monkeypatch.setattr(
        update_maintenance.subprocess,
        "run",
        lambda *_args, **_kwargs: next(responses),
    )
    monkeypatch.setattr(update_maintenance.time, "sleep", sleeps.append)

    with pytest.raises(RuntimeError, match="GitHub metadata query failed"):
        update_maintenance.query_batch(
            [("example", "one")], gh="gh", retries=2, timeout=5
        )

    assert sleeps == [1]


def test_query_batch_turns_timeout_into_bounded_sanitized_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    def timeout(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        raise subprocess.TimeoutExpired("gh", 4)

    monkeypatch.setattr(update_maintenance.subprocess, "run", timeout)
    monkeypatch.setattr(update_maintenance.time, "sleep", lambda _seconds: None)

    with pytest.raises(RuntimeError, match="timed out after 4 seconds"):
        update_maintenance.query_batch(
            [("example", "one")], gh="gh", retries=2, timeout=4
        )

    assert calls == 2


def test_query_batch_rejects_unbounded_retry_or_timeout_values() -> None:
    with pytest.raises(ValueError, match="retries"):
        update_maintenance.query_batch(
            [("example", "one")], gh="gh", retries=6, timeout=4
        )
    with pytest.raises(ValueError, match="timeout"):
        update_maintenance.query_batch(
            [("example", "one")], gh="gh", retries=2, timeout=121
        )


def test_query_batch_treats_graphql_errors_as_query_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = subprocess.CompletedProcess(
        [],
        0,
        json.dumps(
            {
                "data": {},
                "errors": [{"message": "API rate limit exceeded"}],
            }
        ),
        "",
    )
    monkeypatch.setattr(
        update_maintenance.subprocess,
        "run",
        lambda *_args, **_kwargs: response,
    )

    with pytest.raises(RuntimeError, match="API rate limit exceeded"):
        update_maintenance.query_batch(
            [("example", "one")], gh="gh", retries=1, timeout=4
        )


def test_reconcile_only_preserves_retired_and_seeds_null_observation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = tmp_path / "tools.json"
    output = tmp_path / "maintenance.json"
    _write_catalog(catalog, [_tool("new", "https://github.com/example/new")])
    _write_output(
        output,
        {
            "retired": {
                "status": "archived",
                "last_activity_at": "2020-01-01",
                "checked_at": "2026-01-01",
                "confidence": "high",
            }
        },
    )
    monkeypatch.setattr(
        update_maintenance,
        "query_batch",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("reconcile-only must not query GitHub")
        ),
    )
    monkeypatch.setattr(update_maintenance, "utc_now", lambda: NOW)

    assert (
        update_maintenance.main(
            [
                "--catalog",
                str(catalog),
                "--output",
                str(output),
                "--reconcile-only",
            ]
        )
        == 0
    )

    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["records"]["retired"]["status"] == "archived"
    assert payload["records"]["retired"]["checked_at"] == "2026-01-01"
    assert payload["records"]["new"]["status"] == "unknown"
    assert payload["records"]["new"]["checked_at"] is None
    assert payload["records"]["new"]["last_attempt_at"] is None


def test_partial_failure_persists_success_and_resume_skips_fresh_batch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = tmp_path / "tools.json"
    output = tmp_path / "maintenance.json"
    _write_catalog(
        catalog,
        [
            _tool("one", "https://github.com/example/one"),
            _tool("two", "https://github.com/example/two"),
        ],
    )
    _write_output(
        output,
        {
            "two": {
                "status": "current",
                "last_activity_at": "2025-01-01",
                "checked_at": "2026-01-01",
                "evidence_url": "https://github.com/example/two",
                "evidence_kind": "github-pushed-at",
                "confidence": "high",
            }
        },
    )
    monkeypatch.setattr(update_maintenance, "utc_now", lambda: NOW)
    first_calls: list[tuple[tuple[str, str], ...]] = []

    def partial(batch, **_kwargs):
        first_calls.append(tuple(batch))
        repository = batch[0]
        if repository == ("example", "two"):
            raise RuntimeError("rate limited")
        return {repository: _github_result(*repository, "2026-09-01T00:00:00Z")}

    monkeypatch.setattr(update_maintenance, "query_batch", partial)
    assert (
        update_maintenance.main(
            [
                "--catalog",
                str(catalog),
                "--output",
                str(output),
                "--batch-size",
                "1",
            ]
        )
        == 1
    )
    failed_payload = json.loads(output.read_text(encoding="utf-8"))
    assert failed_payload["records"]["one"]["checked_at"] == "2026-09-05"
    assert failed_payload["records"]["two"]["status"] == "current"
    assert failed_payload["records"]["two"]["last_activity_at"] == "2025-01-01"
    assert failed_payload["records"]["two"]["checked_at"] == "2026-01-01"
    assert failed_payload["records"]["two"]["last_attempt_at"] == "2026-09-05"
    assert failed_payload["records"]["two"]["observation_error"] == "rate limited"

    resumed_calls: list[tuple[tuple[str, str], ...]] = []

    def resume(batch, **_kwargs):
        resumed_calls.append(tuple(batch))
        repository = batch[0]
        return {repository: _github_result(*repository, "2026-09-02T00:00:00Z")}

    monkeypatch.setattr(update_maintenance, "query_batch", resume)
    assert (
        update_maintenance.main(
            [
                "--catalog",
                str(catalog),
                "--output",
                str(output),
                "--batch-size",
                "1",
            ]
        )
        == 0
    )
    assert resumed_calls == [(('example', 'two'),)]
    resumed_payload = json.loads(output.read_text(encoding="utf-8"))
    assert resumed_payload["records"]["two"]["observation_error"] == ""
    assert resumed_payload["records"]["two"]["checked_at"] == "2026-09-05"


def test_limit_retains_existing_records_and_seeds_unvisited_tools(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = tmp_path / "tools.json"
    output = tmp_path / "maintenance.json"
    _write_catalog(
        catalog,
        [
            _tool("one", "https://github.com/example/one"),
            _tool("two", "https://github.com/example/two"),
        ],
    )
    _write_output(
        output,
        {
            "retired": {
                "status": "unknown",
                "checked_at": None,
                "confidence": "none",
            }
        },
    )
    monkeypatch.setattr(update_maintenance, "utc_now", lambda: NOW)
    monkeypatch.setattr(
        update_maintenance,
        "query_batch",
        lambda batch, **_kwargs: {
            batch[0]: _github_result(*batch[0], "2026-09-01T00:00:00Z")
        },
    )

    assert (
        update_maintenance.main(
            [
                "--catalog",
                str(catalog),
                "--output",
                str(output),
                "--limit",
                "1",
            ]
        )
        == 0
    )

    records = json.loads(output.read_text(encoding="utf-8"))["records"]
    assert records["one"]["status"] == "current"
    assert records["two"]["status"] == "unknown"
    assert records["two"]["checked_at"] is None
    assert records["retired"]["status"] == "unknown"


def test_limit_selects_due_supported_tool_beyond_first_eighty_names(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = tmp_path / "tools.json"
    output = tmp_path / "maintenance.json"
    fresh_names = [f"tool-{index:03}" for index in range(80)]
    tools = [
        _tool(name, f"https://github.com/example/{name}") for name in fresh_names
    ]
    tools.insert(0, _tool("aaa-unsupported", "https://example.org/no-github"))
    tools.append(_tool("tool-999", "https://github.com/example/tool-999"))
    _write_catalog(catalog, tools)
    _write_output(
        output,
        {
            name: {
                "status": "current",
                "last_activity_at": "2026-09-01",
                "checked_at": "2026-09-05",
                "confidence": "high",
            }
            for name in fresh_names
        },
    )
    monkeypatch.setattr(update_maintenance, "utc_now", lambda: NOW)
    calls: list[tuple[tuple[str, str], ...]] = []

    def query(batch, **_kwargs):
        calls.append(tuple(batch))
        return {
            repository: _github_result(*repository, "2026-09-01T00:00:00Z")
            for repository in batch
        }

    monkeypatch.setattr(update_maintenance, "query_batch", query)
    assert update_maintenance.main(
        ["--catalog", str(catalog), "--output", str(output), "--limit", "1"]
    ) == 0
    assert calls == [(('example', 'tool-999'),)]
    records = json.loads(output.read_text(encoding="utf-8"))["records"]
    assert records["tool-999"]["checked_at"] == "2026-09-05"
    assert records["aaa-unsupported"]["checked_at"] is None


def test_repeated_limited_runs_advance_after_failed_query(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = tmp_path / "tools.json"
    output = tmp_path / "maintenance.json"
    _write_catalog(
        catalog,
        [
            _tool(name, f"https://github.com/example/{name}")
            for name in ("one", "two", "three")
        ],
    )
    monkeypatch.setattr(update_maintenance, "utc_now", lambda: NOW)
    calls: list[tuple[tuple[str, str], ...]] = []

    def fail(batch, **_kwargs):
        calls.append(tuple(batch))
        raise RuntimeError("rate limited")

    monkeypatch.setattr(update_maintenance, "query_batch", fail)
    for _ in range(3):
        assert update_maintenance.main(
            ["--catalog", str(catalog), "--output", str(output),
             "--limit", "1", "--retries", "1"]
        ) == 1
    assert calls == [
        (("example", "one"),),
        (("example", "three"),),
        (("example", "two"),),
    ]
    records = json.loads(output.read_text(encoding="utf-8"))["records"]
    assert set(records) == {"one", "two", "three"}
    assert all(record["last_attempt_at"] == "2026-09-05" for record in records.values())


def test_unavailable_repository_preserves_prior_success_and_new_unknown_is_null(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = tmp_path / "tools.json"
    output = tmp_path / "maintenance.json"
    _write_catalog(
        catalog,
        [
            _tool("old", "https://github.com/example/old"),
            _tool("new", "https://github.com/example/new"),
        ],
    )
    _write_output(
        output,
        {
            "old": {
                "status": "current",
                "last_activity_at": "2025-01-01",
                "checked_at": "2026-01-01",
                "evidence_url": "https://github.com/example/old",
                "evidence_kind": "github-pushed-at",
                "confidence": "high",
            }
        },
    )
    monkeypatch.setattr(update_maintenance, "utc_now", lambda: NOW)
    monkeypatch.setattr(
        update_maintenance,
        "query_batch",
        lambda batch, **_kwargs: {repository: None for repository in batch},
    )

    assert (
        update_maintenance.main(
            ["--catalog", str(catalog), "--output", str(output)]
        )
        == 1
    )

    records = json.loads(output.read_text(encoding="utf-8"))["records"]
    assert records["old"]["status"] == "current"
    assert records["old"]["last_activity_at"] == "2025-01-01"
    assert records["old"]["checked_at"] == "2026-01-01"
    assert records["old"]["last_attempt_at"] == "2026-09-05"
    assert "unavailable" in records["old"]["observation_error"]
    assert records["new"]["status"] == "unknown"
    assert records["new"]["checked_at"] is None
    assert records["new"]["last_attempt_at"] == "2026-09-05"


def test_force_refreshes_an_otherwise_fresh_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = tmp_path / "tools.json"
    output = tmp_path / "maintenance.json"
    _write_catalog(catalog, [_tool("one", "https://github.com/example/one")])
    _write_output(
        output,
        {
            "one": {
                "status": "current",
                "last_activity_at": "2026-09-01",
                "checked_at": "2026-09-05",
                "evidence_url": "https://github.com/example/one",
                "evidence_kind": "github-pushed-at",
                "confidence": "high",
            }
        },
    )
    monkeypatch.setattr(update_maintenance, "utc_now", lambda: NOW)
    calls: list[tuple[tuple[str, str], ...]] = []

    def query(batch, **_kwargs):
        calls.append(tuple(batch))
        return {
            batch[0]: _github_result(*batch[0], "2026-09-02T00:00:00Z")
        }

    monkeypatch.setattr(update_maintenance, "query_batch", query)
    assert (
        update_maintenance.main(
            ["--catalog", str(catalog), "--output", str(output)]
        )
        == 0
    )
    assert calls == []

    assert (
        update_maintenance.main(
            ["--catalog", str(catalog), "--output", str(output), "--force"]
        )
        == 0
    )
    assert calls == [(('example', 'one'),)]


@pytest.mark.parametrize(
    ("years", "pushed_at"),
    [
        (3, "2023-09-05T12:00:00Z"),
        (5, "2021-09-05T12:00:00Z"),
    ],
)
def test_refresh_uses_exact_calendar_year_cutoff(
    years: int,
    pushed_at: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = tmp_path / f"tools-{years}.json"
    output = tmp_path / f"maintenance-{years}.json"
    _write_catalog(catalog, [_tool("one", "https://github.com/example/one")])
    monkeypatch.setattr(update_maintenance, "utc_now", lambda: NOW)
    monkeypatch.setattr(
        update_maintenance,
        "query_batch",
        lambda batch, **_kwargs: {
            batch[0]: _github_result(*batch[0], pushed_at)
        },
    )

    assert (
        update_maintenance.main(
            [
                "--catalog",
                str(catalog),
                "--output",
                str(output),
                "--stale-years",
                str(years),
            ]
        )
        == 0
    )

    assert json.loads(output.read_text(encoding="utf-8"))["records"]["one"][
        "status"
    ] == "stale"

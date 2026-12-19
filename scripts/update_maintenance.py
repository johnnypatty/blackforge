#!/usr/bin/env python3
"""Build resumable evidence-based maintenance metadata."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.parse
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CATALOG = ROOT / "src" / "blackforge" / "data" / "tools.json"
DEFAULT_OUTPUT = ROOT / "src" / "blackforge" / "data" / "maintenance.json"
DEFAULT_RETRIES = 3
DEFAULT_TIMEOUT_SECONDS = 30
MAX_RETRIES = 5
MAX_TIMEOUT_SECONDS = 120
SOURCE = "GitHub GraphQL repository pushedAt/archive metadata"

sys.path.insert(0, str(ROOT / "src"))

from blackforge.catalog import Catalog, CatalogError
from blackforge.maintenance import (
    MaintenanceError,
    MaintenanceEvidence,
    MaintenanceSnapshot,
    classify_maintenance,
    observation_freshness,
    read_maintenance,
    validate_stale_years,
)
from blackforge.storage import atomic_write_json_durable


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def github_repository(url: str) -> tuple[str, str] | None:
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    if (parsed.hostname or "").casefold() not in {"github.com", "www.github.com"}:
        return None
    parts = [urllib.parse.unquote(item) for item in parsed.path.split("/") if item]
    if len(parts) < 2:
        return None
    owner, name = parts[:2]
    name = name.removesuffix(".git")
    if not owner or not name:
        return None
    return owner, name


def _safe_error(value: object) -> str:
    text = str(value).strip() or "GitHub query failed without details"
    text = re.sub(
        r"(?i)(authorization\s*:\s*)[^\r\n]+",
        r"\1[redacted]",
        text,
    )
    text = re.sub(
        r"(?i)\b(?:gh[oprsu]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+)\b",
        "[redacted]",
        text,
    )
    return text[:500]


def query_batch(
    repositories: list[tuple[str, str]],
    *,
    gh: str,
    retries: int = DEFAULT_RETRIES,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[tuple[str, str], dict[str, object] | None]:
    if retries < 1 or retries > MAX_RETRIES:
        raise ValueError(f"retries must be between 1 and {MAX_RETRIES}")
    if timeout < 1 or timeout > MAX_TIMEOUT_SECONDS:
        raise ValueError(
            f"timeout must be between 1 and {MAX_TIMEOUT_SECONDS} seconds"
        )
    aliases: list[tuple[str, tuple[str, str]]] = []
    fields: list[str] = []
    for index, (owner, name) in enumerate(repositories):
        alias = f"r{index}"
        aliases.append((alias, (owner, name)))
        fields.append(
            f"{alias}: search(query: {json.dumps(f'repo:{owner}/{name}')}, "
            "type: REPOSITORY, first: 1) { nodes { ... on Repository { "
            "nameWithOwner url pushedAt isArchived isDisabled } } }"
        )
    query = "query MaintenanceAudit { " + " ".join(fields) + " }"
    last_error = ""
    for attempt in range(retries):
        try:
            completed = subprocess.run(
                [gh, "api", "graphql", "-f", f"query={query}"],
                check=False,
                text=True,
                capture_output=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            last_error = f"GitHub query timed out after {timeout} seconds"
        except OSError as exc:
            last_error = str(exc)
        else:
            if completed.returncode == 0:
                try:
                    value = json.loads(completed.stdout)
                    errors = value.get("errors")
                    if errors:
                        if not isinstance(errors, list):
                            raise TypeError("GraphQL errors field is malformed")
                        messages = [
                            str(error.get("message", "GraphQL query error"))
                            if isinstance(error, dict)
                            else str(error)
                            for error in errors
                        ]
                        raise TypeError("; ".join(messages))
                    data = value["data"]
                    if not isinstance(data, dict):
                        raise TypeError("GraphQL data is not an object")
                    result: dict[tuple[str, str], dict[str, object] | None] = {}
                    for alias, repository in aliases:
                        search_value = data.get(alias)
                        nodes = (
                            search_value.get("nodes")
                            if isinstance(search_value, dict)
                            else None
                        )
                        candidate = (
                            nodes[0]
                            if isinstance(nodes, list)
                            and nodes
                            and isinstance(nodes[0], dict)
                            else None
                        )
                        expected = f"{repository[0]}/{repository[1]}".casefold()
                        actual_name = candidate.get("nameWithOwner") if candidate else None
                        actual = (
                            actual_name.casefold()
                            if isinstance(actual_name, str)
                            else ""
                        )
                        result[repository] = candidate if actual == expected else None
                    return result
                except (json.JSONDecodeError, KeyError, TypeError) as exc:
                    last_error = str(exc)
            else:
                last_error = completed.stderr or completed.stdout
        if attempt + 1 < retries:
            time.sleep(2**attempt)
    raise RuntimeError(f"GitHub metadata query failed: {_safe_error(last_error)}")


def parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("GitHub pushedAt must contain a timezone")
    return parsed


def safe_evidence_url(value: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(value)
    except ValueError:
        return ""
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username
        or parsed.password
    ):
        return ""
    return value


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def _retry_count(value: str) -> int:
    parsed = _positive_int(value)
    if parsed > MAX_RETRIES:
        raise argparse.ArgumentTypeError(f"must be at most {MAX_RETRIES}")
    return parsed


def _timeout_seconds(value: str) -> int:
    parsed = _positive_int(value)
    if parsed > MAX_TIMEOUT_SECONDS:
        raise argparse.ArgumentTypeError(f"must be at most {MAX_TIMEOUT_SECONDS}")
    return parsed


def _unknown_record(name: str) -> MaintenanceEvidence:
    return MaintenanceEvidence.unknown(
        note=f"No verified maintenance observation exists yet for {name}."
    )


def _load_existing(
    path: Path,
    *,
    stale_years: int,
    as_of: date,
) -> dict[str, MaintenanceEvidence]:
    if not path.exists():
        return {}
    snapshot = read_maintenance(path, stale_years=stale_years, as_of=as_of)
    return dict(snapshot.records)


def _calendar_cutoff(as_of: date, years: int) -> date:
    try:
        return as_of.replace(year=as_of.year - years)
    except ValueError:
        return as_of.replace(year=as_of.year - years, day=28)


def _payload(
    records: Mapping[str, MaintenanceEvidence],
    *,
    now: datetime,
    stale_years: int,
) -> dict[str, object]:
    snapshot = MaintenanceSnapshot(
        records=records,
        generated_at=now.date(),
        source=SOURCE,
    )
    payload = snapshot.to_dict()
    counts: dict[str, int] = {}
    for evidence in snapshot.records.values():
        key = evidence.status.value
        counts[key] = counts.get(key, 0) + 1
    payload.update(
        {
            "stale_years": stale_years,
            "cutoff": _calendar_cutoff(now.date(), stale_years).isoformat(),
            "counts": dict(sorted(counts.items())),
        }
    )
    MaintenanceSnapshot.from_dict(
        payload,
        stale_years=stale_years,
        as_of=now.date(),
    )
    return payload


def _persist(
    path: Path,
    records: Mapping[str, MaintenanceEvidence],
    *,
    now: datetime,
    stale_years: int,
) -> None:
    atomic_write_json_durable(
        path,
        _payload(records, now=now, stale_years=stale_years),
    )


def _successful_observation(
    item: Mapping[str, object] | None,
    *,
    website: str,
    checked_at: date,
    stale_years: int,
) -> MaintenanceEvidence:
    if item is None:
        return MaintenanceEvidence.unknown(
            checked_at=checked_at,
            last_attempt_at=checked_at,
            note="The referenced GitHub repository was unavailable or inaccessible.",
        )
    for field in ("nameWithOwner", "url"):
        if not isinstance(item.get(field), str):
            raise TypeError(f"GitHub {field} must be a string")
    for field in ("isArchived", "isDisabled"):
        if not isinstance(item.get(field), bool):
            raise TypeError(f"GitHub {field} must be a boolean")
    if "pushedAt" not in item or (
        item["pushedAt"] is not None and not isinstance(item["pushedAt"], str)
    ):
        raise TypeError("GitHub pushedAt must be a string or null")
    pushed_at = item.get("pushedAt")
    last_activity = (
        parse_time(pushed_at).date() if isinstance(pushed_at, str) else None
    )
    archived = item["isArchived"] or item["isDisabled"]
    status = classify_maintenance(
        last_activity,
        archived=archived,
        as_of=checked_at,
        stale_years=stale_years,
    )
    evidence_url = safe_evidence_url(item["url"] or website)
    return MaintenanceEvidence(
        status=status,
        last_activity=last_activity,
        checked_at=checked_at,
        last_attempt_at=checked_at,
        observation_error="",
        evidence_url=evidence_url,
        evidence_kind="github-pushed-at",
        confidence="high" if last_activity else "low",
        note=(
            "Classification uses the upstream repository's latest code push. "
            "It does not prove runtime compatibility."
        ),
    )


def _failed_observation(
    previous: MaintenanceEvidence | None,
    *,
    name: str,
    attempted_at: date,
    error: object,
) -> MaintenanceEvidence:
    message = _safe_error(error)
    if previous is None:
        return MaintenanceEvidence.unknown(
            last_attempt_at=attempted_at,
            observation_error=message,
            note=f"No successful maintenance observation exists yet for {name}.",
        )
    return replace(
        previous,
        last_attempt_at=attempted_at,
        observation_error=message,
    )


def _sanitize_existing(path: Path) -> int:
    existing = json.loads(path.read_text(encoding="utf-8"))
    records = existing.get("records")
    if not isinstance(records, dict):
        raise MaintenanceError("existing output has no records object")
    changed = 0
    for record in records.values():
        if not isinstance(record, dict):
            raise MaintenanceError("existing output contains a malformed record")
        original = str(record.get("evidence_url", ""))
        normalized = safe_evidence_url(original)
        if normalized != original:
            record["evidence_url"] = normalized
            changed += 1
    MaintenanceSnapshot.from_dict(existing)
    atomic_write_json_durable(path, existing)
    print(f"Sanitized {changed} evidence URLs in {path}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--gh", default="gh")
    parser.add_argument("--batch-size", type=_positive_int, default=40)
    parser.add_argument("--stale-years", type=int, choices=(3, 5), default=3)
    parser.add_argument("--limit", type=_positive_int)
    parser.add_argument("--retries", type=_retry_count, default=DEFAULT_RETRIES)
    parser.add_argument(
        "--timeout-seconds",
        type=_timeout_seconds,
        default=DEFAULT_TIMEOUT_SECONDS,
    )
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--allow-partial", action="store_true",
                        help="allow reviewed partial results if at least one observation succeeded")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--reconcile-only",
        action="store_true",
        help="reconcile catalog membership without querying GitHub",
    )
    mode.add_argument(
        "--sanitize-existing",
        action="store_true",
        help="normalize unsafe evidence URLs without querying GitHub",
    )
    args = parser.parse_args(argv)
    if args.batch_size > 75:
        parser.error("--batch-size must be between 1 and 75")
    validate_stale_years(args.stale_years)
    if args.sanitize_existing:
        try:
            return _sanitize_existing(args.output)
        except (OSError, json.JSONDecodeError, MaintenanceError) as exc:
            parser.error(str(exc))

    now = utc_now()
    today = now.date()
    try:
        catalog = Catalog.read(args.catalog)
        records = _load_existing(
            args.output,
            stale_years=args.stale_years,
            as_of=today,
        )
    except (CatalogError, MaintenanceError, OSError) as exc:
        parser.error(str(exc))

    websites = {tool.name: tool.website for tool in catalog.tools}
    for name in websites:
        records.setdefault(name, _unknown_record(name))
    _persist(args.output, records, now=now, stale_years=args.stale_years)
    if args.reconcile_only:
        print(f"Reconciled {len(records)} maintenance records in {args.output}")
        return 0

    repositories: dict[str, tuple[str, str]] = {}
    for name, website in websites.items():
        repository = github_repository(website)
        if repository is None:
            if records[name].checked_at is None:
                records[name] = replace(
                    records[name],
                    last_attempt_at=today,
                    evidence_url=safe_evidence_url(website),
                    evidence_kind="unsupported-upstream",
                    note="No supported upstream activity source was available.",
                )
            continue
        repositories[name] = repository
    _persist(args.output, records, now=now, stale_years=args.stale_years)

    due_names = [
        name
        for name in repositories
        if args.force
        or records[name].observation_error
        or observation_freshness(records[name].checked_at, as_of=today) != "fresh"
    ]
    # An attempted failure remains due, but unvisited and older attempts take
    # the next bounded slots so repeated runs advance through the catalog.
    due_names.sort(key=lambda name: (records[name].last_attempt_at or date.min, name))
    if args.limit is not None:
        due_names = due_names[: args.limit]
    repository_tools: dict[tuple[str, str], list[str]] = {}
    for name in due_names:
        repository_tools.setdefault(repositories[name], []).append(name)
    due_repositories = sorted(repository_tools)

    failures = 0
    successes = 0
    for start in range(0, len(due_repositories), args.batch_size):
        batch = due_repositories[start : start + args.batch_size]
        try:
            metadata = query_batch(
                batch,
                gh=args.gh,
                retries=args.retries,
                timeout=args.timeout_seconds,
            )
        except RuntimeError as exc:
            failures += len(batch)
            for repository in batch:
                for name in repository_tools[repository]:
                    records[name] = _failed_observation(
                        records.get(name),
                        name=name,
                        attempted_at=today,
                        error=exc,
                    )
        else:
            for repository in batch:
                item = metadata.get(repository)
                for name in repository_tools[repository]:
                    if item is None:
                        failures += 1
                        records[name] = _failed_observation(
                            records.get(name),
                            name=name,
                            attempted_at=today,
                            error="GitHub repository unavailable or inaccessible",
                        )
                        continue
                    try:
                        records[name] = _successful_observation(
                            item,
                            website=websites[name],
                            checked_at=today,
                            stale_years=args.stale_years,
                        )
                        successes += 1
                    except (MaintenanceError, TypeError, ValueError) as exc:
                        failures += 1
                        records[name] = _failed_observation(
                            records.get(name),
                            name=name,
                            attempted_at=today,
                            error=exc,
                        )
        _persist(args.output, records, now=now, stale_years=args.stale_years)
        print(
            f"Checked {min(start + len(batch), len(due_repositories))}/"
            f"{len(due_repositories)} GitHub repositories",
            file=sys.stderr,
        )

    counts: dict[str, int] = {}
    for record in records.values():
        counts[record.status.value] = counts.get(record.status.value, 0) + 1
    print(f"Wrote {len(records)} maintenance records to {args.output}")
    print("Counts: " + ", ".join(f"{key}={count}" for key, count in counts.items()))
    if failures:
        print(f"Failed observations: {failures}. Successful: {successes}.", file=sys.stderr)
        if not (args.allow_partial and successes):
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Refresh candidate and publication decisions at their external boundaries."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from scripts.catalog_refresh_pr import BRANCH, ROOT, RefreshError, publish_candidate
from scripts.check_release import validate_membership

BASE = "a" * 40
PREVIOUS = "b" * 40
COMMIT = "c" * 40
TREE = "d" * 40


class Boundary:
    def __init__(
        self,
        *,
        previous: str | None = None,
        prs: list[dict] | None = None,
        main: str = BASE,
        failures: tuple[str, ...] = (),
        prior_message: str | None = None,
        prior_author: str | None = None,
    ) -> None:
        self.previous = previous
        self.prs = prs if prs is not None else []
        self.main = main
        self.failures = failures
        self.prior_message = prior_message or (
            "chore: refresh\n\nBlackForge-Refresh: catalog-maintenance-v1\n"
            f"BlackForge-Base: {BASE}\nBlackForge-Previous: none"
        )
        self.prior_author = (
            prior_author or "41898282+github-actions[bot]@users.noreply.github.com"
        )
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        command = " ".join(args)
        if any(word in command for word in self.failures):
            return subprocess.CompletedProcess(args, 1, "", "failure")
        if args[:3] == ["git", "rev-parse", "HEAD"]:
            value = BASE
        elif args[:4] == ["git", "ls-remote", "--heads", "origin"]:
            sha = self.main if args[-1] == "main" else self.previous
            value = f"{sha}\trefs/heads/{args[-1]}" if sha else ""
        elif args[:3] == ["gh", "pr", "list"]:
            value = json.dumps(self.prs)
        elif args[:4] == ["git", "show", "-s", "--format=%B"]:
            value = self.prior_message
        elif args[:4] == ["git", "show", "-s", "--format=%ae"]:
            value = self.prior_author
        elif args[:4] == ["git", "show", "-s", "--format=%P"]:
            value = BASE
        elif args[:2] == ["git", "write-tree"]:
            value = TREE
        elif "commit-tree" in args:
            value = COMMIT
        else:
            value = ""
        return subprocess.CompletedProcess(args, 0, value, "")


def report_file(tmp_path: Path, *, changed: bool = True) -> Path:
    path = tmp_path / "report.json"
    digests = {
        relative.as_posix(): hashlib.sha256((ROOT / relative).read_bytes()).hexdigest()
        for relative in (
            Path("src/blackforge/data/tools.json"),
            Path("src/blackforge/data/maintenance.json"),
        )
    }
    path.write_text(
        json.dumps(
            {
                "status": "ready",
                "changed": changed,
                "base_sha": BASE,
                "digests": digests,
            }
        ),
        encoding="utf-8",
    )
    return path


def owned_pr(
    *, marker: str = PREVIOUS, head: str = PREVIOUS, author: str = "github-actions[bot]"
) -> dict:
    return {
        "number": 7,
        "headRefOid": head,
        "body": f"Candidate\n<!-- blackforge-refresh-head:{marker} -->",
        "author": {"login": author},
        "headRepositoryOwner": {"login": "johnnypatty"},
    }


def test_membership_requires_active_evidence() -> None:
    with pytest.raises(ValueError, match="missing=.*active"):
        validate_membership({"active"}, set(), set())


def test_membership_accepts_only_validated_retired_extras() -> None:
    validate_membership({"active"}, {"active", "retired"}, {"retired"})
    with pytest.raises(ValueError, match="extra=.*stranger"):
        validate_membership({"active"}, {"active", "stranger"}, {"retired"})


def test_release_gate_rejects_new_active_without_evidence(monkeypatch) -> None:
    import blackforge.catalog as catalog_module
    from blackforge.catalog import Catalog
    from blackforge.models import Tool
    from scripts.check_release import main

    original = catalog_module.bundled_catalog()
    candidate = Catalog(
        tools=[*original.tools, Tool("new-active-tool", "1", "test", "blackarch-misc")],
        source=original.source,
        fetched_at=original.fetched_at,
        source_sha256=original.source_sha256,
    )
    monkeypatch.setattr(catalog_module, "bundled_catalog", lambda: candidate)
    with pytest.raises(SystemExit, match="missing=.*new-active-tool"):
        main([])


def test_release_gate_accepts_validated_retired_evidence(monkeypatch) -> None:
    import blackforge.catalog as catalog_module
    from blackforge.catalog import Catalog
    from scripts.check_release import main

    original = catalog_module.bundled_catalog()
    retired = original.tools[0]
    candidate = Catalog(
        tools=original.tools[1:],
        source=original.source,
        fetched_at=original.fetched_at,
        source_sha256=original.source_sha256,
        retirement_history=[
            *original.retirement_history,
            {
                "source": "blackarch",
                "name": retired.name,
                "tool": retired.to_dict(),
                "last_seen_at": original.fetched_at,
                "retired_at": original.fetched_at,
                "returned_at": None,
            }
        ],
    )
    monkeypatch.setattr(catalog_module, "bundled_catalog", lambda: candidate)
    assert main([]) == 0


def test_candidate_flags_retired_preset_reference_for_review(monkeypatch) -> None:
    import blackforge.catalog as catalog_module
    from blackforge.catalog import Catalog
    from scripts.catalog_refresh_pr import _validate_candidate

    original = catalog_module.bundled_catalog()
    retired = original.by_name["amass"]
    candidate = Catalog(
        tools=[tool for tool in original.tools if tool.name != "amass"],
        source=original.source,
        fetched_at=original.fetched_at,
        source_sha256=original.source_sha256,
        retirement_history=[
            *original.retirement_history,
            {
                "source": "blackarch",
                "name": "amass",
                "tool": retired.to_dict(),
                "last_seen_at": original.fetched_at,
                "retired_at": original.fetched_at,
                "returned_at": None,
            }
        ],
    )
    monkeypatch.setattr(catalog_module.Catalog, "read", lambda path: candidate)
    with pytest.raises(RefreshError, match="retired/unknown tool.*review"):
        _validate_candidate(ROOT)


def test_candidate_report_survives_validation_failure(tmp_path: Path) -> None:
    from scripts.catalog_refresh_pr import prepare_candidate

    report = tmp_path / "candidate.json"
    with pytest.raises(ValueError, match="candidate"):
        prepare_candidate(
            tmp_path,
            report,
            runner=lambda args, **kwargs: (_ for _ in ()).throw(
                ValueError("candidate failed")
            ),
        )
    assert json.loads(report.read_text(encoding="utf-8"))["status"] == "blocked"


def test_candidate_reconciles_before_bounded_api_failure_and_keeps_report(
    tmp_path: Path,
) -> None:
    from scripts.catalog_refresh_pr import prepare_candidate

    for relative in (
        Path("src/blackforge/data/tools.json"),
        Path("src/blackforge/data/maintenance.json"),
    ):
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / relative).read_bytes())
    calls: list[list[str]] = []

    def runner(args: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[:3] == ["git", "rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(args, 0, BASE, "")
        if "update_catalog.py" in args[1]:
            return subprocess.CompletedProcess(
                args, 0, '{"reconciliation":{"counts":{}}}', ""
            )
        if "--limit" in args:
            return subprocess.CompletedProcess(args, 1, "", "rate limited")
        return subprocess.CompletedProcess(args, 0, "", "")

    report = tmp_path / "report.json"
    with pytest.raises(RefreshError, match="Command failed"):
        prepare_candidate(tmp_path, report, runner=runner)
    assert calls[-2][-1] == "--reconcile-only"
    assert calls[-1][-3:] == ["--limit", "120", "--allow-partial"]
    assert json.loads(report.read_text(encoding="utf-8"))["status"] == "blocked"


def test_timestamp_only_refresh_does_not_create_proposal(tmp_path, monkeypatch):
    from scripts import catalog_refresh_pr as refresh

    for relative in (refresh.MAINTENANCE, refresh.CATALOG):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"generated_at":"old","records":{}}', encoding="utf-8")

    def runner(args, **kwargs):
        if args[0] == "git":
            return subprocess.CompletedProcess(args, 0, BASE, "")
        (tmp_path / refresh.MAINTENANCE).write_text(
            '{"generated_at":"today","records":{}}', encoding="utf-8"
        )
        return subprocess.CompletedProcess(args, 0, "{}", "")

    monkeypatch.setattr(refresh, "_validate_candidate", lambda root: None)
    result = refresh.prepare_candidate(tmp_path, tmp_path / "report.json", runner=runner)
    assert not result["changed"]


def test_no_change_skips_all_remote_calls(tmp_path: Path) -> None:
    boundary = Boundary()
    assert (
        publish_candidate(
            ROOT,
            report_file(tmp_path, changed=False),
            "johnnypatty/blackforge",
            runner=boundary,
        )
        is None
    )
    assert boundary.calls == []


def test_new_branch_pushes_plain_commit_and_creates_pr(tmp_path: Path) -> None:
    boundary = Boundary()
    assert (
        publish_candidate(
            ROOT, report_file(tmp_path), "johnnypatty/blackforge", runner=boundary
        )
        == COMMIT
    )
    assert ["git", "push", "origin", f"{COMMIT}:refs/heads/{BRANCH}"] in boundary.calls
    assert any(call[:3] == ["gh", "pr", "create"] for call in boundary.calls)
    assert not any("--force" in call for call in boundary.calls)


def test_owned_branch_updates_after_exact_three_way_match(tmp_path: Path) -> None:
    boundary = Boundary(previous=PREVIOUS, prs=[owned_pr()])
    assert (
        publish_candidate(
            ROOT, report_file(tmp_path), "johnnypatty/blackforge", runner=boundary
        )
        == COMMIT
    )
    assert any(call[:3] == ["gh", "pr", "edit"] for call in boundary.calls)
    commit_call = next(call for call in boundary.calls if "commit-tree" in call)
    assert commit_call.count("-p") == 2
    assert commit_call[commit_call.index("-p") + 1] == BASE


@pytest.mark.parametrize(
    "pr",
    [
        owned_pr(marker=BASE),
        owned_pr(head=BASE),
        owned_pr(author="human"),
        {**owned_pr(), "body": "no marker"},
    ],
)
def test_unrecognized_ownership_stops_before_push(tmp_path: Path, pr: dict) -> None:
    boundary = Boundary(previous=PREVIOUS, prs=[pr])
    with pytest.raises(RefreshError, match="ownership"):
        publish_candidate(
            ROOT, report_file(tmp_path), "johnnypatty/blackforge", runner=boundary
        )
    assert not any(call[:2] == ["git", "push"] for call in boundary.calls)


def test_multiple_ownership_markers_are_ambiguous(tmp_path: Path) -> None:
    pr = owned_pr()
    pr["body"] += f"\n<!-- blackforge-refresh-head:{BASE} -->"
    boundary = Boundary(previous=PREVIOUS, prs=[pr])
    with pytest.raises(RefreshError, match="ownership"):
        publish_candidate(
            ROOT, report_file(tmp_path), "johnnypatty/blackforge", runner=boundary
        )
    assert not any(call[:2] == ["git", "push"] for call in boundary.calls)


@pytest.mark.parametrize(
    "message,author",
    [
        ("human commit", "person@example.net"),
        (
            "BlackForge-Refresh: catalog-maintenance-v1",
            "41898282+github-actions[bot]@users.noreply.github.com",
        ),
    ],
)
def test_human_or_incomplete_generated_commit_stops(
    tmp_path: Path, message: str, author: str
) -> None:
    boundary = Boundary(
        previous=PREVIOUS, prs=[owned_pr()], prior_message=message, prior_author=author
    )
    with pytest.raises(RefreshError, match="unrecognized"):
        publish_candidate(
            ROOT, report_file(tmp_path), "johnnypatty/blackforge", runner=boundary
        )
    assert not any(call[:2] == ["git", "push"] for call in boundary.calls)


def test_main_movement_stops_before_publication(tmp_path: Path) -> None:
    boundary = Boundary(main=PREVIOUS)
    with pytest.raises(RefreshError, match="Main moved"):
        publish_candidate(
            ROOT, report_file(tmp_path), "johnnypatty/blackforge", runner=boundary
        )
    assert not any(call[:2] == ["git", "push"] for call in boundary.calls)


def test_candidate_bytes_must_match_prepared_report(tmp_path: Path) -> None:
    path = report_file(tmp_path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["digests"]["src/blackforge/data/tools.json"] = "0" * 64
    path.write_text(json.dumps(payload), encoding="utf-8")
    boundary = Boundary()
    with pytest.raises(RefreshError, match="digest"):
        publish_candidate(ROOT, path, "johnnypatty/blackforge", runner=boundary)
    assert not any(call[:2] == ["git", "push"] for call in boundary.calls)


@pytest.mark.parametrize("failure", ["gh pr list", "git push", "gh pr edit"])
def test_api_or_push_failure_is_not_force_retried(tmp_path: Path, failure: str) -> None:
    boundary = Boundary(previous=PREVIOUS, prs=[owned_pr()], failures=(failure,))
    with pytest.raises(RefreshError, match="Command failed"):
        publish_candidate(
            ROOT, report_file(tmp_path), "johnnypatty/blackforge", runner=boundary
        )
    assert not any("--force" in call for call in boundary.calls)


def test_failed_marker_update_makes_next_run_stop(tmp_path: Path) -> None:
    first = Boundary(previous=PREVIOUS, prs=[owned_pr()], failures=("gh pr edit",))
    with pytest.raises(RefreshError, match="Command failed"):
        publish_candidate(
            ROOT, report_file(tmp_path), "johnnypatty/blackforge", runner=first
        )
    assert any(call[:2] == ["git", "push"] for call in first.calls)
    next_run = Boundary(previous=COMMIT, prs=[owned_pr(marker=PREVIOUS, head=COMMIT)])
    with pytest.raises(RefreshError, match="ownership"):
        publish_candidate(
            ROOT, report_file(tmp_path), "johnnypatty/blackforge", runner=next_run
        )
    assert not any(call[:2] == ["git", "push"] for call in next_run.calls)

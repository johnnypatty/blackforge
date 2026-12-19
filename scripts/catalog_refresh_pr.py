#!/usr/bin/env python3
"""Prepare and safely publish one reviewed catalog/maintenance refresh PR."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CATALOG = Path("src/blackforge/data/tools.json")
MAINTENANCE = Path("src/blackforge/data/maintenance.json")
BRANCH = "bot/catalog-maintenance-refresh"
MARKER = re.compile(r"<!-- blackforge-refresh-head:([0-9a-f]{40}) -->")
SHA = re.compile(r"[0-9a-f]{40}")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


class RefreshError(ValueError):
    """Publication cannot safely proceed without maintainer reconciliation."""


def _run(runner, argv: list[str]) -> str:
    result = runner(argv, capture_output=True, text=True, check=False)
    if result.returncode:
        raise RefreshError(
            f"Command failed: {argv[0]} {argv[1] if len(argv) > 1 else ''}"
        )
    return result.stdout.strip()


def _sha(value: str, label: str) -> str:
    if not SHA.fullmatch(value):
        raise RefreshError(f"Invalid {label} commit identity")
    return value


def _validate_candidate(root: Path) -> None:
    sys.path.insert(0, str(root))
    sys.path.insert(0, str(root / "src"))
    from blackforge.catalog import Catalog
    from blackforge.community import bundled_community_presets, read_community_preset
    from blackforge.maintenance import read_maintenance
    from blackforge.presets import bundled_presets, validate_preset
    from blackforge.sources import (
        V06_ARCH_ADDITIONS,
        bundled_arch_catalog,
        validate_arch_additions,
        validate_install_references,
    )
    from scripts.check_release import validate_membership

    catalog = Catalog.read(root / CATALOG)
    maintenance = read_maintenance(root / MAINTENANCE)
    retired = {
        str(event["name"])
        for event in catalog.retirement_history
        if event["returned_at"] is None
    }
    validate_membership(set(catalog.by_name), set(maintenance.records), retired)
    arch = bundled_arch_catalog()
    validate_arch_additions(
        (tool for tool in arch.tools if tool.name in V06_ARCH_ADDITIONS),
        blackarch=catalog,
    )
    for preset in bundled_presets():
        try:
            validate_preset(preset, blackarch=catalog, arch=arch)
        except (ValueError, RuntimeError) as exc:
            raise RefreshError(
                f"Built-in preset {preset.id} references a retired/unknown tool; "
                "maintainer review is required"
            ) from exc
    source = tuple(
        read_community_preset(path, require_reviewed=True)
        for path in sorted((root / "community/presets").glob("*.json"))
    )
    if not source or [item.to_dict() for item in source] != [
        item.to_dict() for item in bundled_community_presets()
    ]:
        raise RefreshError("Community preset source/index mismatch")
    for preset in source:
        try:
            validate_install_references(preset.packages, blackarch=catalog, arch=arch)
        except (ValueError, RuntimeError) as exc:
            raise RefreshError(
                f"Community preset {preset.id} references a retired/unknown tool; "
                "maintainer review is required"
            ) from exc


def _meaningful_content(raw: bytes) -> dict:
    document = json.loads(raw)
    for key in ("generated_at", "fetched_at", "cutoff", "source_sha256"):
        document.pop(key, None)
    return document


def prepare_candidate(
    root: Path, report_path: Path, *, runner=subprocess.run
) -> dict[str, object]:
    """Write the artifact report even when generation or validation fails."""

    report: dict[str, object] = {"status": "blocked", "changed": False}
    try:
        base = _sha(_run(runner, ["git", "rev-parse", "HEAD"]), "base")
        report["base_sha"] = base
        before = {path: (root / path).read_bytes() for path in (CATALOG, MAINTENANCE)}
        report["catalog"] = json.loads(
            _run(
                runner,
                [sys.executable, str(root / "scripts/update_catalog.py"), "--json"],
            )
        )
        _run(
            runner,
            [
                sys.executable,
                str(root / "scripts/update_maintenance.py"),
                "--reconcile-only",
            ],
        )
        _run(
            runner,
            [
                sys.executable,
                str(root / "scripts/update_maintenance.py"),
                "--limit",
                "120",
                "--allow-partial",
            ],
        )
        _run(
            runner,
            [sys.executable, str(root / "scripts/update_arch_catalog.py"), "--check"],
        )
        _validate_candidate(root)
        report["changed"] = any(
            _meaningful_content((root / path).read_bytes()) != _meaningful_content(before[path])
            for path in before
        )
        report["digests"] = {
            str(path).replace("\\", "/"): hashlib.sha256(
                (root / path).read_bytes()
            ).hexdigest()
            for path in before
        }
        report["status"] = "ready"
        return report
    except Exception as exc:
        report["reason"] = str(exc)[:500]
        raise
    finally:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def _remote_head(runner, branch: str) -> str | None:
    output = _run(runner, ["git", "ls-remote", "--heads", "origin", branch])
    if not output:
        return None
    rows = output.splitlines()
    if len(rows) != 1 or len(rows[0].split()) != 2:
        raise RefreshError("Ambiguous remote branch state")
    return _sha(rows[0].split()[0], "remote branch")


def _owned_previous(runner, head: str) -> None:
    _run(runner, ["git", "fetch", "--no-tags", "origin", head])
    current = head
    for _ in range(100):
        message = _run(runner, ["git", "show", "-s", "--format=%B", current])
        author = _run(runner, ["git", "show", "-s", "--format=%ae", current])
        parents = _run(runner, ["git", "show", "-s", "--format=%P", current]).split()
        base_match = re.search(r"(?m)^BlackForge-Base: ([0-9a-f]{40})$", message)
        prior_match = re.search(
            r"(?m)^BlackForge-Previous: (none|[0-9a-f]{40})$", message
        )
        prior = prior_match.group(1) if prior_match else ""
        expected = [base_match.group(1)] if base_match else []
        if prior and prior != "none":
            expected.append(prior)
        if (
            not re.search(r"(?m)^BlackForge-Refresh: catalog-maintenance-v1$", message)
            or author != "41898282+github-actions[bot]@users.noreply.github.com"
            or not prior_match
            or parents != expected
        ):
            raise RefreshError(
                "Remote branch contains a human or unrecognized commit; "
                "maintainer reconciliation required"
            )
        if prior == "none":
            return
        current = prior
    raise RefreshError("Generated branch history exceeds the ownership review bound")


def publish_candidate(
    root: Path, report_path: Path, repo: str, *, runner=subprocess.run
) -> str | None:
    """Use only plain fast-forward pushes; never rewrite an unknown branch."""

    if not REPO.fullmatch(repo):
        raise RefreshError("Invalid repository name")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if report.get("status") != "ready":
        raise RefreshError("Candidate was not validated")
    if not report.get("changed"):
        return None
    digests = report.get("digests")
    if not isinstance(digests, dict) or any(
        digests.get(str(path).replace("\\", "/"))
        != hashlib.sha256((root / path).read_bytes()).hexdigest()
        for path in (CATALOG, MAINTENANCE)
    ):
        raise RefreshError("Candidate digest differs from prepared report")
    base = _sha(str(report.get("base_sha", "")), "candidate base")
    if _sha(_run(runner, ["git", "rev-parse", "HEAD"]), "checkout") != base:
        raise RefreshError("Candidate checkout differs from validated base")
    main = _remote_head(runner, "main")
    if main != base:
        raise RefreshError(
            "Main moved; maintainer reconciliation or a new candidate is required"
        )
    previous = _remote_head(runner, BRANCH)
    prs = json.loads(
        _run(
            runner,
            [
                "gh",
                "pr",
                "list",
                "--repo",
                repo,
                "--head",
                BRANCH,
                "--state",
                "open",
                "--json",
                "number,headRefOid,body,author,headRepositoryOwner",
            ],
        )
    )
    if not isinstance(prs, list) or len(prs) > 1:
        raise RefreshError("Ambiguous refresh PR state")
    if previous is None and prs:
        raise RefreshError("Open refresh PR has no remote branch")
    if previous is not None:
        if len(prs) != 1:
            raise RefreshError("Refresh branch has no single open ownership PR")
        pr = prs[0]
        markers = MARKER.findall(str(pr.get("body", "")))
        if (
            pr.get("author", {}).get("login") != "github-actions[bot]"
            or pr.get("headRepositoryOwner", {}).get("login") != repo.split("/", 1)[0]
            or markers != [previous]
            or pr.get("headRefOid") != previous
        ):
            raise RefreshError(
                "Refresh ownership marker/head mismatch; maintainer reconciliation required"
            )
        _owned_previous(runner, previous)
    _validate_candidate(root)
    _run(runner, ["git", "add", "--", str(CATALOG), str(MAINTENANCE)])
    tree = _sha(_run(runner, ["git", "write-tree"]), "candidate tree")
    message = (
        "chore: refresh catalog and maintenance evidence\n\n"
        "BlackForge-Refresh: catalog-maintenance-v1\n"
        f"BlackForge-Base: {base}\n"
        f"BlackForge-Previous: {previous or 'none'}\n"
    )
    command = [
        "git",
        "-c",
        "user.name=github-actions[bot]",
        "-c",
        "user.email=41898282+github-actions[bot]@users.noreply.github.com",
        "commit-tree",
        tree,
        "-p",
        base,
    ]
    if previous:
        command.extend(["-p", previous])
    commit = _sha(_run(runner, [*command, "-m", message]), "generated")
    # A non-forced push fails closed if the remote moved after the ownership check.
    _run(runner, ["git", "push", "origin", f"{commit}:refs/heads/{BRANCH}"])
    body = (
        "Automated candidate only. Maintainer: inspect the diff and artifact, "
        "approve token-created PR checks, require exact-candidate validation, "
        "and merge manually. No catalog tool was executed.\n\n"
        f"<!-- blackforge-refresh-head:{commit} -->"
    )
    if previous:
        _run(
            runner,
            ["gh", "pr", "edit", str(prs[0]["number"]), "--repo", repo, "--body", body],
        )
    else:
        _run(
            runner,
            [
                "gh",
                "pr",
                "create",
                "--repo",
                repo,
                "--base",
                "main",
                "--head",
                BRANCH,
                "--title",
                "chore: reviewed catalog refresh",
                "--body",
                body,
            ],
        )
    return commit


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("prepare", "publish"))
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--repo", default="")
    args = parser.parse_args(argv)
    try:
        if args.mode == "prepare":
            prepare_candidate(ROOT, args.report)
        else:
            publish_candidate(ROOT, args.report, args.repo)
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"Refresh stopped: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

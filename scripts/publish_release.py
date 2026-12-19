"""Create a release only for an existing annotated tag and verified bundle."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

if __package__:
    from .check_release import _validate_bundle
else:
    from check_release import _validate_bundle


class PublicationError(RuntimeError):
    """A safe, non-sensitive diagnostic for a refused publication."""


def _assets(bundle: Path, version: str) -> list[str]:
    if bundle.is_symlink() or not bundle.is_dir():
        raise PublicationError("Missing or unsafe release directory")
    files = sorted(bundle.iterdir())
    if any(p.is_symlink() or not p.is_file() or not p.stat().st_size for p in files):
        raise PublicationError("Expected only nonempty regular release files")
    try:
        # Recheck the exact filenames, checksums, binary metadata and SBOM
        # after artifact download. Notes are used as the body, not uploaded.
        _validate_bundle(bundle, version)
    except (SystemExit, TypeError, ValueError) as exc:
        raise PublicationError("Release bundle verification failed") from exc
    return [str(path) for path in files if path.name != "RELEASE_NOTES.md"]


def _api(runner, endpoint: str, *options: str):
    result = runner(
        ["gh", "api", endpoint, *options],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if result.returncode:
        raise PublicationError("GitHub API request failed")
    return json.loads(result.stdout)


def _verify_remote(runner, repo: str, tag: str, commit: str) -> None:
    # Require a successful, complete listing (including drafts with write
    # access). A failed release lookup is never evidence of absence.
    pages = _api(runner, f"repos/{repo}/releases?per_page=100", "--paginate", "--slurp")
    if not isinstance(pages, list) or not pages:
        raise PublicationError("Missing release listing")
    for page in pages:
        if not isinstance(page, list):
            raise PublicationError("Invalid release listing")
        for release in page:
            name = release.get("tag_name") if isinstance(release, dict) else None
            if not isinstance(name, str) or not name.strip():
                raise PublicationError("Missing release tag")
            if name == tag:
                raise PublicationError("Release already exists; assets are immutable")

    ref = _api(runner, f"repos/{repo}/git/ref/tags/{tag}")
    if not isinstance(ref, dict) or ref.get("ref") != f"refs/tags/{tag}":
        raise PublicationError("Missing or mismatched tag ref")
    target = ref.get("object")
    if not isinstance(target, dict) or target.get("type") != "tag":
        raise PublicationError("An annotated tag is required")
    sha = target.get("sha")
    if not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{40}", sha):
        raise PublicationError("Invalid annotated tag identity")
    annotation = _api(runner, f"repos/{repo}/git/tags/{sha}")
    if (
        not isinstance(annotation, dict)
        or annotation.get("tag") != tag
        or annotation.get("sha") != sha
    ):
        raise PublicationError("Mismatched annotated tag")
    obj = annotation.get("object")
    if (
        not isinstance(obj, dict)
        or obj.get("type") != "commit"
        or obj.get("sha") != commit
    ):
        raise PublicationError("Tag does not point directly to the verified commit")


def main(argv: list[str] | None = None, *, runner=subprocess.run) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument(
        "--check-only", action="store_true", help="Preflight without publishing"
    )
    args = parser.parse_args(argv)
    try:
        if not re.fullmatch(r"v(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", args.tag):
            raise PublicationError("Expected a vMAJOR.MINOR.PATCH tag")
        if not re.fullmatch("[0-9a-f]{40}", args.commit) or args.commit == "0" * 40:
            raise PublicationError("Expected a full commit SHA")
        if not re.fullmatch(
            r"[a-zA-Z0-9][a-zA-Z0-9-]*/[a-zA-Z0-9_][a-zA-Z0-9_.-]*", args.repo
        ):
            raise PublicationError("Expected owner/repository")
        version = args.tag[1:]
        bundle = args.bundle.absolute()
        assets = _assets(bundle, version)
        _verify_remote(runner, args.repo, args.tag, args.commit)
        if not args.check_only:
            result = runner(
                [
                    "gh",
                    "release",
                    "create",
                    args.tag,
                    "--repo",
                    args.repo,
                    "--verify-tag",
                    "--title",
                    f"BlackForge {version}",
                    "--notes-file",
                    str(bundle / "RELEASE_NOTES.md"),
                    *assets,
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=600,
            )
            if result.returncode:
                raise PublicationError(
                    "Release creation failed; inspect remote state before retrying"
                )
    except PublicationError as exc:
        print(f"Release stopped: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, subprocess.SubprocessError):
        print("Release stopped: file, API response or command failure", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

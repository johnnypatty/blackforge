from __future__ import annotations

import hashlib
import json
import shlex
import subprocess
from pathlib import Path

import pytest

from scripts import publish_release
from scripts.build_release_sbom import build_release_sbom

TAG = "v1.2.3"
COMMIT = "a" * 40
ANNOTATION = "b" * 40
REPO = "example/blackforge"
REF = f"repos/{REPO}/git/ref/tags/{TAG}"
OBJECT = f"repos/{REPO}/git/tags/{ANNOTATION}"
RELEASES = f"repos/{REPO}/releases?per_page=100"


class GitHub:
    """Only allow GET requests for this repository and record any writes."""

    def __init__(self) -> None:
        self.api = {
            REF: {
                "ref": "refs/tags/v1.2.3",
                "object": {"type": "tag", "sha": ANNOTATION},
            },
            OBJECT: {
                "tag": TAG,
                "sha": ANNOTATION,
                "object": {"type": "commit", "sha": COMMIT},
            },
            RELEASES: [[{"tag_name": "v0.6.0"}]],
        }
        self.calls = []
        self.writes = []
        self.fail = None

    def __call__(self, cmd, **kwargs):
        assert isinstance(cmd, list) and not kwargs.get("shell")
        assert kwargs["capture_output"] and kwargs["timeout"] > 0
        self.calls.append(cmd)
        if cmd[:2] == ["gh", "api"]:
            endpoint = cmd[2]
            assert cmd[3:] == (
                ["--paginate", "--slurp"] if endpoint == RELEASES else []
            )
            output = json.dumps(self.api[endpoint])
        else:
            self.writes.append(cmd)
            assert cmd[:3] == ["gh", "release", "create"]
            endpoint = "create"
            output = "https://github.com/example/blackforge/releases/tag/v1.2.3"
        if self.fail == endpoint:
            return subprocess.CompletedProcess(
                cmd, 1, "private output", "private error"
            )
        return subprocess.CompletedProcess(cmd, 0, output, "")


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    root = tmp_path / "dist"
    root.mkdir()
    artifacts = [
        root / "blackforge_cli-1.2.3.tar.gz",
        root / "blackforge_cli-1.2.3-py3-none-any.whl",
        root / "blackforge-1.2.3-1-any.pkg.tar.zst",
    ]
    for file in artifacts:
        file.write_bytes(file.name.encode())
    build_release_sbom(artifacts, root / "blackforge-1.2.3.cdx.json", version="1.2.3")
    for prefix, artifact in [
        ("blackforge", artifacts[0]),
        ("blackforge-bin", artifacts[2]),
    ]:
        digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
        (root / f"{prefix}-PKGBUILD").write_text(f"sha256sums=('{digest}')\n")
        (root / f"{prefix}.SRCINFO").write_text(f"\tsha256sums = {digest}\n")
    (root / "RELEASE_NOTES.md").write_text("Notes")
    (root / "SHA256SUMS").write_text(
        "".join(
            f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
            for path in sorted(root.glob("blackforge*"))
        )
    )
    return root


def publish(bundle, gh, *extra, tag=TAG, repo=REPO, commit=COMMIT):
    return publish_release.main(
        [
            "--tag",
            tag,
            "--commit",
            commit,
            "--repo",
            repo,
            "--bundle",
            str(bundle),
            *extra,
        ],
        runner=gh,
    )


def test_create_once_for_exact_annotated_tag_and_verified_bundle(bundle: Path) -> None:
    gh = GitHub()
    assert publish(bundle, gh) == 0
    assert {cmd[2] for cmd in gh.calls[:-1]} == {REF, OBJECT, RELEASES}
    (create,) = gh.writes
    assert create[:11] == [
        "gh",
        "release",
        "create",
        TAG,
        "--repo",
        REPO,
        "--verify-tag",
        "--title",
        "BlackForge 1.2.3",
        "--notes-file",
        str(bundle / "RELEASE_NOTES.md"),
    ]
    assert sorted(create[11:]) == sorted(
        str(path) for path in bundle.iterdir() if path.name != "RELEASE_NOTES.md"
    )


def test_workflow_preflights_before_attesting_then_publishes_exact_event(
    bundle, monkeypatch
):
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/release.yml").read_text(encoding="utf-8")
    job = workflow.split("\n  publish:", 1)[1]
    before, after = job.split("uses: actions/attest@")
    assert "actions/checkout@" in before and "persist-credentials: false" in before
    assert "name: blackforge-release" in before and "path: dist" in before
    assert "subject-path: dist/*" in after
    monkeypatch.chdir(bundle.parent)
    gh = GitHub()
    for step, writes in [(before, 0), (after, 1)]:
        (command,) = [
            line.strip()
            for line in step.replace("\\\n", " ").splitlines()
            if line.strip().startswith("python scripts/publish_release.py")
        ]
        args = shlex.split(command)[2:]
        env = {"$RELEASE_TAG": TAG, "$GITHUB_SHA": COMMIT, "$GITHUB_REPOSITORY": REPO}
        assert publish_release.main([env.get(arg, arg) for arg in args], runner=gh) == 0
        assert len(gh.writes) == writes


def test_preflight_validates_without_publishing_and_rechecks_after_attestation(bundle):
    gh = GitHub()
    gh.api[RELEASES] = [[]]
    assert publish(bundle, gh, "--check-only") == 0
    assert {cmd[2] for cmd in gh.calls} == {REF, OBJECT, RELEASES}
    assert not gh.writes
    gh.api[RELEASES].append([{"tag_name": TAG}])
    assert publish(bundle, gh) != 0
    assert not gh.writes


@pytest.mark.parametrize("draft", [True, False])
def test_existing_release_on_later_page_is_immutable(bundle, capsys, draft):
    gh = GitHub()
    gh.api[RELEASES].append([{"tag_name": TAG, "draft": draft}])
    assert publish(bundle, gh) != 0
    assert not gh.writes
    assert "already exists" in capsys.readouterr().err


@pytest.mark.parametrize(
    "endpoint,data",
    [
        (REF, None),
        (REF, {"ref": "refs/tags/v1.2.3", "object": {"type": "commit", "sha": COMMIT}}),
        (REF, {"ref": "refs/tags/v1.2.3", "object": {"type": "tag", "sha": "short"}}),
        (
            REF,
            {"ref": "refs/tags/v0.6.0", "object": {"type": "tag", "sha": ANNOTATION}},
        ),
        (OBJECT, {}),
        (
            OBJECT,
            {
                "tag": TAG,
                "sha": ANNOTATION,
                "object": {"type": "commit", "sha": "c" * 40},
            },
        ),
        (
            OBJECT,
            {"tag": TAG, "sha": ANNOTATION, "object": {"type": "tag", "sha": COMMIT}},
        ),
        (
            OBJECT,
            {"tag": TAG, "sha": COMMIT, "object": {"type": "commit", "sha": COMMIT}},
        ),
        (
            OBJECT,
            {
                "tag": "v0.6.0",
                "sha": ANNOTATION,
                "object": {"type": "commit", "sha": COMMIT},
            },
        ),
        (RELEASES, []),
        (RELEASES, [{}]),
        (RELEASES, [[{}]]),
        (RELEASES, [[{"tag_name": None}]]),
    ],
)
def test_inconclusive_api_data_never_authorizes_creation(bundle, endpoint, data):
    gh = GitHub()
    gh.api[endpoint] = data
    assert publish(bundle, gh) != 0
    assert not gh.writes


@pytest.mark.parametrize("failure", [REF, OBJECT, RELEASES, "create"])
def test_failed_command_is_not_retried_or_disclosed(bundle, capsys, failure):
    gh = GitHub()
    gh.fail = failure
    assert publish(bundle, gh) != 0
    assert len(gh.writes) == (1 if failure == "create" else 0)
    captured = capsys.readouterr()
    assert "private" not in captured.err + captured.out


@pytest.mark.parametrize(
    "invalid",
    [
        {"tag": "v1.02.3"},
        {"tag": "v1.2.3\n"},
        {"tag": "v1.2.3-rc"},
        {"tag": "v1.2.4"},
        {"repo": "../forge"},
        {"repo": "a/b/c"},
        {"repo": "a/.."},
        {"commit": "abc123"},
        {"commit": "z" * 40},
    ],
)
def test_invalid_identity_rejected_before_network(bundle, invalid):
    gh = GitHub()
    assert publish(bundle, gh, **invalid) != 0
    assert not gh.calls


@pytest.mark.parametrize(
    "defect", ["missing", "extra", "directory", "tampered", "empty"]
)
def test_unsafe_bundle_rejected_before_network(bundle, defect):
    gh = GitHub()
    if defect == "missing":
        (bundle / "SHA256SUMS").unlink()
    elif defect == "extra":
        (bundle / "blackforge-unreviewed").write_bytes(b"other")
    elif defect == "directory":
        (bundle / "unexpected").mkdir()
    elif defect == "empty":
        (bundle / "RELEASE_NOTES.md").write_bytes(b"")
    else:
        (bundle / "blackforge_cli-1.2.3.tar.gz").write_bytes(b"changed")
    assert publish(bundle, gh) != 0
    assert not gh.calls


@pytest.mark.parametrize("directory", [True, False])
def test_symlink_bundle_or_asset_rejected_before_network(bundle, directory):
    gh = GitHub()
    original = bundle if directory else bundle / "RELEASE_NOTES.md"
    target = original.rename(bundle.parent / "target")
    try:
        original.symlink_to(target, target_is_directory=directory)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows requires permission to create symlinks")
        raise
    assert publish(bundle, gh) != 0
    assert not gh.calls

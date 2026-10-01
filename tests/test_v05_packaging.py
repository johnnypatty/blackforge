from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from scripts.build_release_sbom import build_release_sbom
from scripts.check_packaging import validate_packaging
from scripts.check_release import _validate_bundle
from scripts.render_binary_aur import render_binary_aur_metadata

ROOT = Path(__file__).resolve().parents[1]


def _text(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def _scalar(text: str, name: str) -> str:
    match = re.search(rf"(?m)^{re.escape(name)}=([^\n#]+)", text)
    assert match is not None
    return match.group(1).strip(" '\"")


def test_aur_recipes_credit_owner_and_have_no_install_hooks() -> None:
    for name in ("blackforge", "blackforge-bin"):
        text = _text(f"packaging/aur/{name}/PKGBUILD")
        assert "@johnnypatty" in text
        assert "126328003+johnnypatty@users.noreply.github.com" in text
        assert "install=" not in text
        assert "systemctl enable" not in text
        assert "sha256sums=('SKIP')" not in text
        assert re.search(r"sha256sums=\('[0-9a-f]{64}'\)", text)
        assert "Zero-Clause BSD" in _text(f"packaging/aur/{name}/LICENSE")


def test_srcinfo_matches_release_version() -> None:
    for name in ("blackforge", "blackforge-bin"):
        text = _text(f"packaging/aur/{name}/.SRCINFO")
        assert f"pkgbase = {name}" in text
        assert f"pkgname = {name}" in text
        assert "pkgver = 0.6.0" in text
        assert "pkgrel = 1" in text


def test_source_and_binary_recipes_use_expected_release_assets() -> None:
    source = _text("packaging/aur/blackforge/PKGBUILD")
    binary = _text("packaging/aur/blackforge-bin/PKGBUILD")
    assert "blackforge_cli-${pkgver}.tar.gz" in source
    assert "blackforge-${pkgver}-${pkgrel}-any.pkg.tar.zst" in binary
    assert "/releases/download/v${pkgver}/" in source
    assert "/releases/download/v${pkgver}/" in binary

    binary_srcinfo = _text("packaging/aur/blackforge-bin/.SRCINFO")
    assert (
        binary_srcinfo.index("noextract =")
        < binary_srcinfo.index("source =")
        < binary_srcinfo.index("sha256sums =")
    )


def test_release_versions_and_export_ignores_are_aligned() -> None:
    assert 'version = "0.6.0"' in _text("pyproject.toml")
    assert '__version__ = "0.6.0"' in _text("src/blackforge/__init__.py")
    assert _scalar(_text("packaging/arch/PKGBUILD"), "pkgver") == "0.6.0"
    assert "/packaging/aur export-ignore" in _text(".gitattributes")


def test_native_arch_package_provisions_shared_transaction_lock() -> None:
    rule = _text("packaging/systemd/blackforge.tmpfiles")
    pkgbuild = _text("packaging/arch/PKGBUILD")

    assert "d /run/lock/blackforge 1777 root root -" in rule
    assert "f /run/lock/blackforge/transaction.lock 0666 root root -" in rule
    assert "packaging/systemd/blackforge.tmpfiles" in pkgbuild
    assert "usr/lib/tmpfiles.d/blackforge.conf" in pkgbuild


def test_packaging_policy_validator_accepts_current_recipes() -> None:
    assert validate_packaging(ROOT, "0.6.0") == []


def test_release_sbom_hashes_and_sorts_artifacts(tmp_path: Path) -> None:
    (tmp_path / "z.whl").write_bytes(b"wheel")
    (tmp_path / "a.tar.gz").write_bytes(b"source")
    output = tmp_path / "blackforge-0.5.0.cdx.json"
    value = build_release_sbom(
        [tmp_path / "z.whl", tmp_path / "a.tar.gz"],
        output,
        version="0.5.0",
        timestamp="2026-08-08T00:00:00Z",
    )
    assert [item["name"] for item in value["components"]] == ["a.tar.gz", "z.whl"]
    assert all(item["hashes"][0]["alg"] == "SHA-256" for item in value["components"])
    assert json.loads(output.read_text(encoding="utf-8")) == value


def test_release_sbom_uses_source_date_epoch_when_timestamp_is_omitted(
    monkeypatch, tmp_path: Path
) -> None:
    artifact = tmp_path / "blackforge.whl"
    artifact.write_bytes(b"wheel")
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1786147200")
    value = build_release_sbom(
        [artifact],
        tmp_path / "blackforge.cdx.json",
        version="0.5.0",
    )
    assert value["metadata"]["timestamp"] == "2026-08-08T00:00:00Z"


def test_release_workflow_builds_native_asset_and_attests_bundle() -> None:
    text = _text(".github/workflows/release.yml")
    assert "actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6" in text
    assert "id-token: write" in text
    assert "attestations: write" in text
    assert "packages: write" not in text
    assert "blackforge-${version}-1-any.pkg.tar.zst" in text
    assert "blackforge-${version}.cdx.json" in text
    assert "branches: [main]" in text
    assert 'tag="v${version}"' in text
    assert 'ref="refs/tags/$RELEASE_TAG"' in text
    assert 'if tag_ref="$(gh api' in text
    assert "2>/dev/null || true" not in text
    assert "GITHUB_REF_NAME#v" not in text


def test_obsolete_version_specific_publishers_are_removed() -> None:
    assert not (ROOT / ".github/workflows/bootstrap-v04.yml").exists()


def test_arch_container_workflows_install_git_before_checkout() -> None:
    ci = _text(".github/workflows/ci.yml")
    for section_name in ("arch-linux-smoke", "aur-packaging"):
        section = ci.split(f"  {section_name}:", 1)[1]
        install_line = next(
            line
            for line in section.splitlines()
            if "pacman -Syu --noconfirm" in line and "git" in line
        )
        assert section.index(install_line) < section.index("uses: actions/checkout@")
    aur = ci.split("  aur-packaging:", 1)[1]
    assert 'chown -R builder:builder "$GITHUB_WORKSPACE"' not in aur
    assert 'chown -R builder:builder "$candidate_dir"' in aur
    assert "chown -R builder:builder packaging/aur" not in aur
    assert aur.index('tree="$(git -c safe.directory=') < aur.index(
        'chown -R builder:builder "$candidate_dir"'
    )
    assert 'git -c safe.directory="$GITHUB_WORKSPACE" show' in aur
    assert "python scripts/build_source_archive.py" in aur
    assert "python scripts/render_source_aur.py" in aur
    assert (
        'sha256sum "${candidate_dir}/blackforge_cli-${version}.tar.gz"'
        in aur
    )

    smoke = ci.split("  arch-linux-smoke:", 1)[1].split("  aur-packaging:", 1)[0]
    assert "mirror recommend" in smoke
    assert "mirror apply" in smoke
    assert "pacman -Syy --noconfirm" in smoke
    assert "test -s /var/lib/pacman/sync/blackarch.db" in smoke
    assert "pacman -Sl blackarch" not in smoke

    downloads = _text(".github/workflows/package-downloads.yml")
    assert downloads.index("pacman -Syu --noconfirm git") < downloads.index(
        "uses: actions/checkout@"
    )

    release = _text(".github/workflows/release.yml").split("  arch-package:", 1)[1]
    assert release.index("pacman -Syu --noconfirm git") < release.index(
        "uses: actions/checkout@"
    )
    assert 'chown -R builder:builder "$GITHUB_WORKSPACE"' not in release
    assert "chown -R builder:builder packaging/arch dist" in release


def test_release_bundle_validator_detects_tampered_asset(tmp_path: Path) -> None:
    artifacts = [
        tmp_path / "blackforge_cli-0.5.0.tar.gz",
        tmp_path / "blackforge_cli-0.5.0-py3-none-any.whl",
        tmp_path / "blackforge-0.5.0-1-any.pkg.tar.zst",
    ]
    for index, path in enumerate(artifacts):
        path.write_bytes(f"asset-{index}".encode())
    build_release_sbom(
        artifacts,
        tmp_path / "blackforge-0.5.0.cdx.json",
        version="0.5.0",
        timestamp="2026-08-08T00:00:00Z",
    )
    for name in (
        "blackforge-PKGBUILD",
        "blackforge.SRCINFO",
    ):
        (tmp_path / name).write_text(name, encoding="utf-8")
    binary_pkgbuild, binary_srcinfo = render_binary_aur_metadata(
        artifacts[2],
        "sha256sums=('" + "0" * 64 + "')\n",
        "\tsha256sums = " + "0" * 64 + "\n",
    )
    (tmp_path / "blackforge-bin-PKGBUILD").write_text(
        binary_pkgbuild,
        encoding="utf-8",
    )
    (tmp_path / "blackforge-bin.SRCINFO").write_text(
        binary_srcinfo,
        encoding="utf-8",
    )
    (tmp_path / "RELEASE_NOTES.md").write_text("notes", encoding="utf-8")
    checksum_paths = sorted(tmp_path.glob("blackforge*"), key=lambda path: path.name)
    (tmp_path / "SHA256SUMS").write_text(
        "".join(
            f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
            for path in checksum_paths
        ),
        encoding="utf-8",
    )
    _validate_bundle(tmp_path, "0.5.0")
    (tmp_path / "blackforge-bin-PKGBUILD").write_text(
        "sha256sums=('" + "0" * 64 + "')\n",
        encoding="utf-8",
    )
    checksum_paths = sorted(tmp_path.glob("blackforge*"), key=lambda path: path.name)
    (tmp_path / "SHA256SUMS").write_text(
        "".join(
            f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
            for path in checksum_paths
        ),
        encoding="utf-8",
    )
    try:
        _validate_bundle(tmp_path, "0.5.0")
    except SystemExit as exc:
        assert "binary aur pkgbuild" in str(exc).casefold()
    else:
        raise AssertionError("mismatched binary AUR metadata was accepted")
    artifacts[0].write_bytes(b"tampered")
    try:
        _validate_bundle(tmp_path, "0.5.0")
    except SystemExit as exc:
        assert "checksum" in str(exc).casefold()
    else:
        raise AssertionError("tampered release asset was accepted")


def test_v05_commands_and_trust_boundaries_are_documented() -> None:
    readme = _text("README.md")
    commands = _text("docs/COMMANDS.md")
    manpage = _text("docs/blackforge.1")
    release = _text("docs/releases/v0.5.0.md")
    for text in (readme, commands, manpage, release):
        assert "workspace" in text
        assert "doctor --fix" in text
        assert "community compare" in text
    assert "@johnnypatty" in readme
    assert "@johnnypatty" in release
    assert "AUR publication" in release
    assert "downloadability" in readme.casefold()
    assert "runtime" in readme.casefold()


def test_v05_history_is_preserved_and_site_tracks_v06() -> None:
    assert "## 0.5.0 - 2026-08-08" in _text("CHANGELOG.md")
    assert "## 0.6.0 - 2026-08-11" in _text("CHANGELOG.md")
    assert "BlackForge 0.6" in _text("site/index.html")
    assert "Workspace" in _text("site/wiki/index.html")

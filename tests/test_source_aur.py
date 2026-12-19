from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import render_source_aur

ROOT = Path(__file__).resolve().parents[1]
PKGBUILD = ROOT / "packaging/aur/blackforge/PKGBUILD"
SRCINFO = ROOT / "packaging/aur/blackforge/.SRCINFO"


def _archive(tmp_path: Path) -> Path:
    archive = tmp_path / "blackforge_cli-0.7.0.tar.gz"
    archive.write_bytes(b"fixture")
    return archive


def test_render_source_metadata_binds_exact_archive_without_changing_other_fields(
    tmp_path: Path,
) -> None:
    archive = _archive(tmp_path)
    pkgbuild_template = PKGBUILD.read_text(encoding="utf-8")
    srcinfo_template = SRCINFO.read_text(encoding="utf-8")

    pkgbuild, srcinfo = render_source_aur.render_source_aur_metadata(
        archive, pkgbuild_template, srcinfo_template
    )

    digest = hashlib.sha256(b"fixture").hexdigest()
    assert "sha256sums=('" + digest + "')" in pkgbuild
    assert "\tsha256sums = " + digest in srcinfo
    assert pkgbuild.replace(digest, "da10c1832b33b9837c55b0ffa553d540314c8fd9022a7c18f331de9e896d7992") == pkgbuild_template
    assert srcinfo.replace(digest, "da10c1832b33b9837c55b0ffa553d540314c8fd9022a7c18f331de9e896d7992") == srcinfo_template


def test_render_source_metadata_rejects_wrong_archive_identity(tmp_path: Path) -> None:
    archive = tmp_path / "other.tar.gz"
    archive.write_bytes(b"fixture")
    with pytest.raises(render_source_aur.SourceAurError, match="identity"):
        render_source_aur.render_source_aur_metadata(
            archive, PKGBUILD.read_text(encoding="utf-8"), SRCINFO.read_text(encoding="utf-8")
        )


def test_renderer_cli_writes_candidate_outputs_without_mutating_templates(tmp_path: Path) -> None:
    archive = _archive(tmp_path)
    original_pkgbuild_text = PKGBUILD.read_text(encoding="utf-8")
    original_srcinfo_text = SRCINFO.read_text(encoding="utf-8")
    original_pkgbuild_path = tmp_path / "original.PKGBUILD"
    original_srcinfo_path = tmp_path / "original.SRCINFO"
    original_pkgbuild_path.write_text(original_pkgbuild_text, encoding="utf-8")
    original_srcinfo_path.write_text(original_srcinfo_text, encoding="utf-8")
    output_pkgbuild = tmp_path / "candidate" / "PKGBUILD"
    output_srcinfo = tmp_path / "candidate" / ".SRCINFO"

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/render_source_aur.py"),
            "--archive", str(archive),
            "--pkgbuild-template", str(original_pkgbuild_path),
            "--srcinfo-template", str(original_srcinfo_path),
            "--pkgbuild-output", str(output_pkgbuild),
            "--srcinfo-output", str(output_srcinfo),
        ],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert original_pkgbuild_path.read_text(encoding="utf-8") == original_pkgbuild_text
    assert original_srcinfo_path.read_text(encoding="utf-8") == original_srcinfo_text
    assert "sha256sums=('" + hashlib.sha256(b"fixture").hexdigest() + "')" in output_pkgbuild.read_text(encoding="utf-8")
    assert "\tsha256sums = " + hashlib.sha256(b"fixture").hexdigest() in output_srcinfo.read_text(encoding="utf-8")


@pytest.mark.parametrize("target", ("PKGBUILD", ".SRCINFO"))
@pytest.mark.parametrize("defect", ("malformed", "multiple"))
def test_renderer_rejects_malformed_or_multiple_checksum_rows(
    tmp_path: Path, target: str, defect: str
) -> None:
    archive = _archive(tmp_path)
    pkgbuild = PKGBUILD.read_text(encoding="utf-8")
    srcinfo = SRCINFO.read_text(encoding="utf-8")
    if target == "PKGBUILD":
        row = "sha256sums=('da10c1832b33b9837c55b0ffa553d540314c8fd9022a7c18f331de9e896d7992')"
        replacement = "sha256sums=('SKIP')" if defect == "malformed" else row + "\n" + row
        pkgbuild = pkgbuild.replace(row, replacement)
    else:
        row = "\tsha256sums = da10c1832b33b9837c55b0ffa553d540314c8fd9022a7c18f331de9e896d7992"
        replacement = "\tsha256sums = SKIP" if defect == "malformed" else row + "\n" + row
        srcinfo = srcinfo.replace(row, replacement)

    with pytest.raises(render_source_aur.SourceAurError, match="sha256sums"):
        render_source_aur.render_source_aur_metadata(archive, pkgbuild, srcinfo)


def test_renderer_rejects_srcinfo_identity_mismatch(tmp_path: Path) -> None:
    archive = _archive(tmp_path)
    srcinfo = SRCINFO.read_text(encoding="utf-8").replace(
        "blackforge_cli-0.7.0.tar.gz::", "other-0.7.0.tar.gz::"
    )
    with pytest.raises(render_source_aur.SourceAurError, match="source"):
        render_source_aur.render_source_aur_metadata(
            archive, PKGBUILD.read_text(encoding="utf-8"), srcinfo
        )


def test_renderer_preserves_unrelated_text_containing_checksum_row(tmp_path: Path) -> None:
    archive = _archive(tmp_path)
    pkgbuild = PKGBUILD.read_text(encoding="utf-8")
    srcinfo = SRCINFO.read_text(encoding="utf-8")
    pkgbuild_comment = "# " + next(
        row for row in pkgbuild.splitlines() if row.startswith("sha256sums=")
    )
    srcinfo_comment = "# " + next(
        row for row in srcinfo.splitlines() if "sha256sums = " in row
    )

    rendered_pkgbuild, rendered_srcinfo = render_source_aur.render_source_aur_metadata(
        archive,
        pkgbuild_comment + "\n" + pkgbuild,
        srcinfo_comment + "\n" + srcinfo,
    )

    assert rendered_pkgbuild.startswith(pkgbuild_comment + "\n")
    assert rendered_srcinfo.startswith(srcinfo_comment + "\n")


def test_renderer_rejects_source_url_mismatch_even_with_matching_basename(
    tmp_path: Path,
) -> None:
    archive = _archive(tmp_path)
    srcinfo = SRCINFO.read_text(encoding="utf-8").replace(
        "https://github.com/johnnypatty/blackforge/releases/download/v0.7.0/",
        "https://example.invalid/other/releases/download/v0.7.0/",
    )
    with pytest.raises(render_source_aur.SourceAurError, match="source"):
        render_source_aur.render_source_aur_metadata(
            archive, PKGBUILD.read_text(encoding="utf-8"), srcinfo
        )


def test_renderer_rejects_additional_architecture_checksum_array(tmp_path: Path) -> None:
    archive = _archive(tmp_path)
    pkgbuild = PKGBUILD.read_text(encoding="utf-8")
    pkgbuild += "\nsha256sums_x86_64=('" + "a" * 64 + "')\n"
    with pytest.raises(render_source_aur.SourceAurError, match="sha256sums"):
        render_source_aur.render_source_aur_metadata(
            archive, pkgbuild, SRCINFO.read_text(encoding="utf-8")
        )


def test_renderer_rejects_additional_architecture_source_array(tmp_path: Path) -> None:
    archive = _archive(tmp_path)
    pkgbuild = PKGBUILD.read_text(encoding="utf-8")
    pkgbuild += '\nsource_x86_64=("https://example.invalid/other.tar.gz")\n'
    with pytest.raises(render_source_aur.SourceAurError, match="source"):
        render_source_aur.render_source_aur_metadata(
            archive, pkgbuild, SRCINFO.read_text(encoding="utf-8")
        )


def test_renderer_rejects_additional_architecture_srcinfo_source(tmp_path: Path) -> None:
    srcinfo = SRCINFO.read_text(encoding="utf-8")
    srcinfo += "\n\tsource_aarch64 = https://example.invalid/other.tar.gz\n"
    with pytest.raises(render_source_aur.SourceAurError, match="source"):
        render_source_aur.render_source_aur_metadata(
            _archive(tmp_path), PKGBUILD.read_text(encoding="utf-8"), srcinfo
        )

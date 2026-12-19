from __future__ import annotations

import hashlib
import sys
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from blackforge.backend import (
    PACMAN_PLAN_SEPARATOR,
    BackendError,
    CommandResult,
    PacmanBackend,
    Runner,
    _config_lines_and_digest,
    validate_package_names,
)
from blackforge.plan_v2 import StateFingerprint
from blackforge.sources import (
    InstallSource,
    SourceQualifiedReference,
)


def test_package_name_validation() -> None:
    assert validate_package_names(
        ["nmap", "python-tool_git", "nmap", "lib32-thing"]
    ) == [
        "nmap",
        "python-tool_git",
        "lib32-thing",
    ]


@pytest.mark.parametrize(
    "name",
    ["", "nmap;id", "../pkg", "pkg name", "$(id)", "--noconfirm", "-Rns", ":"],
)
def test_package_name_rejects_shell_syntax(name: str) -> None:
    with pytest.raises(BackendError):
        validate_package_names([name])


def test_non_linux_backend_is_unsupported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("blackforge.backend.platform.system", lambda: "Windows")
    assert PacmanBackend().supported is False


def test_install_command_is_list_form(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = PacmanBackend(dry_run=True, assume_yes=True)
    monkeypatch.setattr(PacmanBackend, "supported", property(lambda self: True))
    monkeypatch.setattr(backend, "_privileged", lambda args: ["sudo", *args])
    result = backend.install(["nmap"])
    assert result.planned is True
    assert result.args == [
        "sudo",
        "pacman",
        "-S",
        "--needed",
        "--noconfirm",
        "--",
        "nmap",
    ]


def test_runner_wraps_operating_system_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "blackforge.backend.subprocess.run",
        lambda *args, **kwargs: (_ for _ in ()).throw(PermissionError("denied")),
    )
    with pytest.raises(BackendError, match="Unable to run pacman"):
        Runner().run(["pacman", "-Q"])


def test_dry_run_does_not_suppress_read_only_commands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "blackforge.backend.subprocess.run",
        lambda *args, **kwargs: CompletedProcess(args[0], 0, "result", ""),
    )
    result = Runner(dry_run=True).run(["pacman", "-Q"], capture=True)
    assert result.planned is False
    assert result.stdout == "result"


def test_runner_tee_captures_and_streams_both_outputs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    result = Runner().run(
        [
            sys.executable,
            "-c",
            (
                "import sys; "
                "print('visible stdout'); "
                "print('failed retrieving file', file=sys.stderr)"
            ),
        ],
        tee=True,
    )

    displayed = capsys.readouterr()
    assert result.returncode == 0
    assert result.stdout.splitlines() == ["visible stdout"]
    assert result.stderr.splitlines() == ["failed retrieving file"]
    assert displayed.out == result.stdout
    assert displayed.err == result.stderr


@pytest.mark.parametrize("operation", ["install", "remove", "upgrade"])
def test_pacman_mutations_capture_while_streaming(
    operation: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = PacmanBackend(assume_yes=True)
    monkeypatch.setattr(PacmanBackend, "supported", property(lambda self: True))
    monkeypatch.setattr(backend, "_privileged", list)
    calls: list[dict[str, object]] = []

    def run(args, **kwargs):
        calls.append({"args": list(args), **kwargs})
        return CommandResult(list(args), 0)

    monkeypatch.setattr(backend.runner, "run", run)
    getattr(backend, operation)(["nmap"])

    assert calls[0]["mutating"] is True
    assert calls[0]["tee"] is True


def test_package_executable_query_failure_is_not_hidden(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = PacmanBackend()
    monkeypatch.setattr(
        backend.runner,
        "run",
        lambda *args, **kwargs: CommandResult(["pacman"], 1, stderr="not installed"),
    )
    with pytest.raises(BackendError, match="Unable to inspect"):
        backend.package_executables("nmap")


def test_repo_configuration_follows_include_files(tmp_path: Path) -> None:
    included = tmp_path / "repositories.conf"
    included.write_text("[blackarch]\nServer = https://example.test/\n", encoding="utf-8")
    config = tmp_path / "pacman.conf"
    config.write_text(f"Include = {included}\n", encoding="utf-8")
    assert PacmanBackend()._config_has_repository(config, "blackarch") is True


def test_pacman_config_allows_the_same_mirrorlist_in_multiple_repositories(
    tmp_path: Path,
) -> None:
    mirrors = tmp_path / "mirrorlist"
    mirrors.write_text("Server = https://mirror.example/$repo/os/$arch\n", encoding="utf-8")
    config = tmp_path / "pacman.conf"
    config.write_text(
        f"[core]\nInclude = {mirrors}\n[extra]\nInclude = {mirrors}\n",
        encoding="utf-8",
    )

    lines, digest = _config_lines_and_digest(config)

    assert lines.count("Server = https://mirror.example/$repo/os/$arch") == 2
    assert len(digest) == 64


def test_changed_strap_requires_exact_reviewed_sha256(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = b"#!/bin/sh\nprintf test\n"
    digest = hashlib.sha256(data).hexdigest()

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def geturl(self) -> str:
            return "https://blackarch.org/strap.sh"

        def read(self, _limit: int) -> bytes:
            return data

    monkeypatch.setattr("blackforge.backend.urllib.request.urlopen", lambda *a, **k: Response())
    backend = PacmanBackend()
    with pytest.raises(BackendError, match="strap-sha256"):
        backend.download_strap()
    monkeypatch.setattr("blackforge.backend.EXPECTED_STRAP_SHA1", hashlib.sha1(data).hexdigest())
    with pytest.raises(BackendError, match="SHA-256"):
        backend.download_strap()
    path, actual_digest, _, matched = backend.download_strap(reviewed_sha256=digest)
    try:
        assert actual_digest == digest
        assert matched is False
    finally:
        path.unlink()
    monkeypatch.setattr("blackforge.backend.EXPECTED_STRAP_SHA256", digest)
    with pytest.raises(BackendError, match="explicitly reviewed"):
        backend.download_strap(reviewed_sha256="0" * 64)


def _recording_transaction_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[PacmanBackend, list[list[str]]]:
    backend = PacmanBackend()
    calls: list[list[str]] = []
    monkeypatch.setattr(PacmanBackend, "supported", property(lambda _self: True))
    monkeypatch.setattr(backend, "_privileged", lambda args: ["sudo", *args])

    def run(args, **_kwargs):
        calls.append(list(args))
        return CommandResult(list(args), 0)

    monkeypatch.setattr(backend.runner, "run", run)
    return backend, calls


def test_plan_evidence_and_stage_use_equivalent_needed_targets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend, calls = _recording_transaction_backend(monkeypatch)

    backend.plan_evidence("install", ["blackarch/amass", "extra/nmap"])
    backend.stage(["blackarch/amass", "extra/nmap"], tmp_path / "cache")

    assert calls[0][:4] == ["pacman", "-Sp", "--needed", "--print-format"]
    assert calls[0][-3:] == ["--", "blackarch/amass", "extra/nmap"]
    assert calls[1][-3:] == ["--", "blackarch/amass", "extra/nmap"]
    assert "--downloadonly" in calls[1]
    assert calls[1][0] == "sudo"


def test_full_upgrade_never_refreshes_databases_after_confirmation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend, calls = _recording_transaction_backend(monkeypatch)

    backend.plan_evidence("upgrade", [])
    backend.apply_transaction("upgrade", [])

    assert calls[0][:2] == ["pacman", "-Sup"]
    assert calls[1][1:3] == ["pacman", "-Su"]
    assert all("-y" not in call for call in calls)


def test_repository_refresh_is_one_noninteractive_operation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend, calls = _recording_transaction_backend(monkeypatch)

    evidence = backend.plan_evidence("refresh", [])
    result = backend.apply_transaction("refresh", [])

    assert evidence["packages"] == []
    assert result.args[-3:] == ["pacman", "-Sy", "--noconfirm"]
    assert calls == [["sudo", "pacman", "-Sy", "--noconfirm"]]


def test_remove_translates_reviewed_identity_to_installed_name() -> None:
    backend = PacmanBackend()
    reference = SourceQualifiedReference(
        source=InstallSource.OFFICIAL_ARCH,
        repository="extra",
        name="nmap",
    )

    assert backend.operation_targets("remove", [reference]) == ("nmap",)
    assert backend.transaction_argv("remove", ["nmap"], purge=True) == (
        "pacman",
        "-Rns",
        "--noconfirm",
        "--",
        "nmap",
    )


def test_state_fingerprint_binds_config_databases_and_signature_policy(
    tmp_path: Path,
) -> None:
    config = tmp_path / "pacman.conf"
    config.write_text(
        "[options]\n"
        "Architecture = x86_64\n"
        "SigLevel = Required TrustedOnly DatabaseOptional\n"
        "[core]\n"
        "Server = https://mirror.example/$repo/os/$arch\n"
        "[extra]\n"
        "Server = https://mirror.example/$repo/os/$arch\n"
        "[blackarch]\n"
        "SigLevel = PackageRequired PackageTrustedOnly DatabaseOptional\n"
        "Server = https://blackarch.example/$repo/os/$arch\n",
        encoding="utf-8",
    )
    sync = tmp_path / "sync"
    sync.mkdir()
    (sync / "extra.db").write_bytes(b"extra")
    (sync / "blackarch.db").write_bytes(b"blackarch")
    keyring = tmp_path / "gnupg"
    keyring.mkdir()
    (keyring / "pubring.kbx").write_bytes(b"trusted keyring")
    backend = PacmanBackend()
    backend.pacman_config = config
    backend.sync_database_root = sync
    backend.keyring_root = keyring

    value = backend.state_fingerprint()

    assert list(value) == [
        "architecture",
        "database_sha256",
        "keyring_ready",
        "keyring_sha256",
        "pacman_config_sha256",
        "repository_order",
        "signature_policies",
    ]
    assert value["repository_order"] == ["core", "extra", "blackarch"]
    assert value["database_sha256"] == sorted(value["database_sha256"])
    assert all(
        policy["package_required"] and policy["package_trusted_only"]
        for policy in value["signature_policies"]
    )


def test_plan_evidence_parses_pacman_security_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = PacmanBackend()
    monkeypatch.setattr(PacmanBackend, "supported", property(lambda _self: True))
    output = PACMAN_PLAN_SEPARATOR.join(
        (
            "nmap",
            "7.99-3",
            "extra",
            "x86_64",
            "1234",
            "nmap-7.99-3-x86_64.pkg.tar.zst",
            "a" * 64,
            "base64-signature",
            "glibc libpcap",
            "nmap-git",
            "nmap-old",
        )
    )
    monkeypatch.setattr(
        backend.runner,
        "run",
        lambda args, **_kwargs: CommandResult(list(args), 0, stdout=output),
    )

    package = backend.plan_evidence("install", ["extra/nmap"])["packages"][0]

    assert package["reference"] == "arch:extra/nmap"
    assert package["dependencies"] == ("glibc", "libpcap")
    assert package["conflicts"] == ("nmap-git",)
    assert package["replaces"] == ("nmap-old",)
    assert package["sha256"] == "a" * 64


@pytest.mark.parametrize("siglevel", ["Never", "Required TrustAll"])
def test_untrusted_signature_policy_fails_before_mutation(
    tmp_path: Path,
    siglevel: str,
) -> None:
    config = tmp_path / "pacman.conf"
    config.write_text(
        f"[options]\nArchitecture = x86_64\nSigLevel = {siglevel}\n"
        "[extra]\nServer = https://mirror.example/$repo/os/$arch\n",
        encoding="utf-8",
    )
    sync = tmp_path / "sync"
    sync.mkdir()
    (sync / "extra.db").write_bytes(b"extra")
    keyring = tmp_path / "gnupg"
    keyring.mkdir()
    (keyring / "pubring.kbx").write_bytes(b"trusted keyring")
    backend = PacmanBackend()
    backend.pacman_config = config
    backend.sync_database_root = sync
    backend.keyring_root = keyring
    reference = SourceQualifiedReference(
        InstallSource.OFFICIAL_ARCH,
        "extra",
        "nmap",
    )
    state = StateFingerprint.from_mapping(backend.state_fingerprint())

    with pytest.raises(BackendError, match="trusted package signatures"):
        backend.require_signature_policy("install", [reference], state)


def test_repository_override_cannot_weaken_global_trusted_policy(
    tmp_path: Path,
) -> None:
    config = tmp_path / "pacman.conf"
    config.write_text(
        "[options]\nArchitecture = x86_64\n"
        "SigLevel = Required TrustedOnly DatabaseOptional\n"
        "[extra]\nSigLevel = PackageTrustAll\n"
        "Server = https://mirror.example/$repo/os/$arch\n",
        encoding="utf-8",
    )
    sync = tmp_path / "sync"
    sync.mkdir()
    (sync / "extra.db").write_bytes(b"extra")
    keyring = tmp_path / "gnupg"
    keyring.mkdir()
    (keyring / "pubring.kbx").write_bytes(b"trusted keyring")
    backend = PacmanBackend()
    backend.pacman_config = config
    backend.sync_database_root = sync
    backend.keyring_root = keyring
    state = StateFingerprint.from_mapping(backend.state_fingerprint())
    reference = SourceQualifiedReference(
        InstallSource.OFFICIAL_ARCH,
        "extra",
        "nmap",
    )

    with pytest.raises(BackendError, match="trusted package signatures"):
        backend.require_signature_policy("install", [reference], state)

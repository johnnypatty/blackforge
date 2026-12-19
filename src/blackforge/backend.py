from __future__ import annotations

import codecs
import glob
import hashlib
import locale
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .catalog import bundled_catalog
from .plan_v2 import RepositorySignaturePolicy, StateFingerprint
from .sources import (
    InstallReferenceResolver,
    SourceQualifiedReference,
    bundled_arch_catalog,
)

BLACKARCH_STRAP_URL = "https://blackarch.org/strap.sh"
EXPECTED_STRAP_SHA1 = "d338a4bb95d9e09f97508da68ac9e17d963b85f6"
EXPECTED_STRAP_SHA256 = "dc0737cc75d64d03e9ec2212f989f17cdcf0162c2db5980e256093e293abfb8b"
PACKAGE_NAME = re.compile(r"^[a-zA-Z0-9@._+][a-zA-Z0-9@._+-]*$")
REPOSITORY_NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")
MAX_STRAP_BYTES = 1024 * 1024
PACMAN_PLAN_SEPARATOR = "\x1f"
PACMAN_PLAN_FORMAT = PACMAN_PLAN_SEPARATOR.join(
    ("%n", "%v", "%r", "%a", "%s", "%f", "%h", "%g", "%D", "%H", "%R")
)


class BackendError(RuntimeError):
    pass


@dataclass(slots=True)
class CommandResult:
    args: list[str]
    returncode: int
    stdout: str = ""
    stderr: str = ""
    planned: bool = False


class Runner:
    def __init__(self, *, dry_run: bool = False) -> None:
        self.dry_run = dry_run

    def run(
        self,
        args: Sequence[str],
        *,
        capture: bool = False,
        tee: bool = False,
        timeout: int | None = None,
        mutating: bool = False,
    ) -> CommandResult:
        command = list(args)
        if self.dry_run and mutating:
            return CommandResult(command, 0, planned=True)
        try:
            if tee:
                completed = self._run_tee(command, timeout=timeout)
            else:
                completed = subprocess.run(
                    command,
                    check=False,
                    text=True,
                    capture_output=capture,
                    timeout=timeout,
                )
        except FileNotFoundError as exc:
            raise BackendError(f"Command not found: {command[0]}") from exc
        except subprocess.TimeoutExpired as exc:
            raise BackendError(f"Command timed out: {' '.join(command)}") from exc
        except OSError as exc:
            raise BackendError(f"Unable to run {command[0]}: {exc}") from exc
        return CommandResult(
            args=command,
            returncode=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
        )

    @staticmethod
    def _run_tee(
        command: Sequence[str],
        *,
        timeout: int | None,
    ) -> subprocess.CompletedProcess[str]:
        """Capture both streams while forwarding them to the active terminal."""
        process = subprocess.Popen(
            list(command),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if process.stdout is None or process.stderr is None:
            process.kill()
            process.wait()
            raise BackendError("Unable to capture command output")

        encoding = locale.getpreferredencoding(False)
        stdout_chunks: list[str] = []
        stderr_chunks: list[str] = []

        def pump(stream, destination, chunks: list[str]) -> None:
            decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
            try:
                while data := stream.read1(4096):
                    text = decoder.decode(data)
                    chunks.append(text)
                    try:
                        destination.write(text)
                        destination.flush()
                    except (BrokenPipeError, OSError, UnicodeError):
                        pass
                tail = decoder.decode(b"", final=True)
                if tail:
                    chunks.append(tail)
                    try:
                        destination.write(tail)
                        destination.flush()
                    except (BrokenPipeError, OSError, UnicodeError):
                        pass
            finally:
                stream.close()

        threads = (
            threading.Thread(
                target=pump,
                args=(process.stdout, sys.stdout, stdout_chunks),
                daemon=True,
            ),
            threading.Thread(
                target=pump,
                args=(process.stderr, sys.stderr, stderr_chunks),
                daemon=True,
            ),
        )
        for thread in threads:
            thread.start()
        try:
            returncode = process.wait(timeout=timeout)
        except BaseException:
            process.kill()
            process.wait()
            raise
        finally:
            for thread in threads:
                thread.join()
        return subprocess.CompletedProcess(
            list(command),
            returncode,
            "".join(stdout_chunks),
            "".join(stderr_chunks),
        )


def validate_package_names(names: Sequence[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for name in names:
        if not PACKAGE_NAME.fullmatch(name):
            raise BackendError(f"Unsafe or invalid package name: {name!r}")
        if name in seen:
            continue
        seen.add(name)
        cleaned.append(name)
    if not cleaned:
        raise BackendError("At least one package is required")
    return cleaned


def validate_package_targets(names: Sequence[str]) -> list[str]:
    targets: list[str] = []
    seen: set[str] = set()
    for value in names:
        if "/" in value:
            if value.count("/") != 1:
                raise BackendError(f"Unsafe or invalid package target: {value!r}")
            repository, package = value.split("/", 1)
            if not REPOSITORY_NAME.fullmatch(repository):
                raise BackendError(f"Unsafe or invalid repository name: {repository!r}")
            validate_package_names([package])
            target = f"{repository}/{package}"
        else:
            target = validate_package_names([value])[0]
        if target not in seen:
            targets.append(target)
            seen.add(target)
    if not targets:
        raise BackendError("At least one package is required")
    return targets


def _split_relation_field(value: str) -> tuple[str, ...]:
    if not value.strip() or value.strip().casefold() == "none":
        return ()
    return tuple(sorted(set(value.split())))


def _parse_plan_evidence(
    stdout: str,
    operation: str,
) -> dict[str, object]:
    if operation == "remove":
        return {
            "packages": [],
            "warnings": [
                (
                    "Removal uses the installed package name because pacman's local "
                    "database does not retain repository provenance."
                )
            ],
        }
    packages: list[dict[str, object]] = []
    for line in stdout.splitlines():
        fields = line.split(PACMAN_PLAN_SEPARATOR)
        if len(fields) != 11:
            continue
        (
            name,
            version,
            repository,
            architecture,
            raw_size,
            filename,
            sha256,
            signature,
            dependencies,
            conflicts,
            replaces,
        ) = fields
        if not PACKAGE_NAME.fullmatch(name) or not REPOSITORY_NAME.fullmatch(
            repository
        ):
            continue
        try:
            size: int | None = int(raw_size)
        except ValueError:
            size = None
        reference = (
            f"blackarch:{name}"
            if repository == "blackarch"
            else f"arch:{repository}/{name}"
        )
        packages.append(
            {
                "reference": reference,
                "target": f"{repository}/{name}",
                "name": name,
                "repository": repository,
                "current_version": "",
                "target_version": version,
                "architecture": architecture,
                "dependencies": _split_relation_field(dependencies),
                "conflicts": _split_relation_field(conflicts),
                "replaces": _split_relation_field(replaces),
                "removes": (),
                "download_size_bytes": size,
                "installed_size_bytes": None,
                "filename": filename,
                "sha256": sha256,
                "signature": signature,
            }
        )
    return {
        "packages": packages,
        "warnings": [
            (
                "Pacman print metadata is planning evidence; pacman remains the final "
                "transaction authority."
            )
        ],
    }


@dataclass(slots=True)
class _SigLevelState:
    package_check: str = "required"
    database_check: str = "required"
    package_trust: str = "trusted-only"
    database_trust: str = "trusted-only"

    def copy(self) -> _SigLevelState:
        return _SigLevelState(
            self.package_check,
            self.database_check,
            self.package_trust,
            self.database_trust,
        )

    def apply(self, tokens: Sequence[str]) -> None:
        for token in tokens:
            folded = token.casefold()
            target = "both"
            if folded.startswith("package"):
                target = "package"
                folded = folded.removeprefix("package")
            elif folded.startswith("database"):
                target = "database"
                folded = folded.removeprefix("database")
            if folded in {"never", "optional", "required"}:
                if target in {"both", "package"}:
                    self.package_check = folded
                if target in {"both", "database"}:
                    self.database_check = folded
            elif folded in {"trustedonly", "trustall"}:
                trust = "trusted-only" if folded == "trustedonly" else "trust-all"
                if target in {"both", "package"}:
                    self.package_trust = trust
                if target in {"both", "database"}:
                    self.database_trust = trust
            else:
                raise BackendError(f"Unsupported pacman SigLevel token: {token!r}")

    def policy(self, repository: str) -> dict[str, object]:
        return {
            "repository": repository,
            "package_required": self.package_check == "required",
            "package_trusted_only": self.package_trust == "trusted-only",
            "database_required": self.database_check == "required",
            "effective_siglevel": [
                f"Package{self.package_check.title().replace('-', '')}",
                (
                    "PackageTrustedOnly"
                    if self.package_trust == "trusted-only"
                    else "PackageTrustAll"
                ),
                f"Database{self.database_check.title().replace('-', '')}",
                (
                    "DatabaseTrustedOnly"
                    if self.database_trust == "trusted-only"
                    else "DatabaseTrustAll"
                ),
            ],
        }


def _config_lines_and_digest(path: Path) -> tuple[list[str], str]:
    root = path.resolve()
    allowed_root = root.parent
    active: set[Path] = set()
    digest = hashlib.sha256()

    def read(current: Path) -> list[str]:
        resolved = current.resolve()
        if resolved in active:
            raise BackendError(f"Pacman configuration include cycle at {resolved}")
        if resolved != allowed_root and allowed_root not in resolved.parents:
            raise BackendError(
                f"Pacman configuration include escapes {allowed_root}: {resolved}"
            )
        active.add(resolved)
        try:
            data = resolved.read_bytes()
        except OSError as exc:
            raise BackendError(f"Unable to read pacman configuration {resolved}: {exc}") from exc
        digest.update(str(resolved).encode("utf-8"))
        digest.update(b"\0")
        digest.update(data)
        try:
            source_lines = data.decode("utf-8").splitlines()
        except UnicodeDecodeError as exc:
            raise BackendError(f"Pacman configuration is not UTF-8: {resolved}") from exc
        result: list[str] = []
        for raw_line in source_lines:
            line = raw_line.split("#", 1)[0].strip()
            match = re.fullmatch(r"Include\s*=\s*(.+)", line)
            if not match:
                result.append(line)
                continue
            pattern = match.group(1).strip()
            matches = sorted(Path(item) for item in glob.glob(pattern))
            if not matches:
                raise BackendError(f"Pacman Include matched no files: {pattern}")
            for included in matches:
                result.extend(read(included))
        active.remove(resolved)
        return result

    lines = read(root)
    return lines, digest.hexdigest()


def _parse_pacman_config(
    path: Path,
) -> tuple[str, list[str], list[dict[str, object]], str]:
    lines, digest = _config_lines_and_digest(path)
    architecture = platform.machine()
    global_state = _SigLevelState()
    repository_states: dict[str, _SigLevelState] = {}
    repository_order: list[str] = []
    section = "options"
    for line in lines:
        if not line:
            continue
        match = re.fullmatch(r"\[([^]]+)\]", line)
        if match:
            section = match.group(1)
            if section.casefold() != "options":
                if not REPOSITORY_NAME.fullmatch(section):
                    raise BackendError(f"Invalid pacman repository name: {section!r}")
                if section in repository_states:
                    raise BackendError(f"Duplicate pacman repository: {section}")
                repository_order.append(section)
                repository_states[section] = global_state.copy()
            continue
        key, separator, raw_value = line.partition("=")
        if not separator:
            continue
        key = key.strip()
        raw_value = raw_value.strip()
        if key == "Architecture" and section.casefold() == "options":
            architecture = (
                platform.machine() if raw_value.casefold() == "auto" else raw_value.split()[0]
            )
        elif key == "SigLevel":
            state = (
                global_state
                if section.casefold() == "options"
                else repository_states[section]
            )
            state.apply(raw_value.split())
        elif key in {"Server", "CacheServer"}:
            parsed = urllib.parse.urlsplit(raw_value)
            if parsed.username or parsed.password:
                raise BackendError("Pacman repository URLs cannot contain credentials")
    policies = [
        repository_states[name].policy(name) for name in sorted(repository_states)
    ]
    return architecture, repository_order, policies, digest


def _directory_digest(path: Path) -> tuple[str, bool]:
    digest = hashlib.sha256()
    ready = False
    if not path.is_dir() or path.is_symlink():
        return digest.hexdigest(), False
    for candidate in sorted(path.rglob("*"), key=lambda item: str(item)):
        if candidate.is_symlink():
            raise BackendError(f"Keyring contains a symlink: {candidate}")
        if not candidate.is_file():
            continue
        data = candidate.read_bytes()
        digest.update(str(candidate.relative_to(path)).encode("utf-8"))
        digest.update(b"\0")
        digest.update(data)
        ready = ready or bool(data)
    return digest.hexdigest(), ready


def _fingerprint_pacman_state(
    pacman_config: Path,
    sync_database_root: Path,
    keyring_root: Path,
) -> dict[str, object]:
    architecture, repository_order, policies, config_digest = _parse_pacman_config(
        pacman_config
    )
    databases: list[list[str]] = []
    try:
        candidates = sorted(sync_database_root.glob("*.db"), key=lambda item: item.name)
    except OSError as exc:
        raise BackendError(f"Unable to enumerate pacman databases: {exc}") from exc
    for candidate in candidates:
        if candidate.is_symlink() or not candidate.is_file():
            raise BackendError(f"Pacman sync database is not a regular file: {candidate}")
        databases.append([candidate.stem, hashlib.sha256(candidate.read_bytes()).hexdigest()])
    keyring_digest, keyring_ready = _directory_digest(keyring_root)
    return {
        "architecture": architecture,
        "database_sha256": databases,
        "keyring_ready": keyring_ready,
        "keyring_sha256": keyring_digest,
        "pacman_config_sha256": config_digest,
        "repository_order": repository_order,
        "signature_policies": policies,
    }


def _validated_cache_dir(cache_dir: Path, *, dry_run: bool) -> Path:
    candidate = cache_dir.absolute()
    if not candidate.is_absolute():
        raise BackendError("The staging cache directory must be absolute")
    cursor = candidate
    existing: list[Path] = []
    while True:
        if cursor.exists() or cursor.is_symlink():
            existing.append(cursor)
        if cursor.parent == cursor:
            break
        cursor = cursor.parent
    if any(path.is_symlink() for path in existing):
        raise BackendError("The staging cache path cannot contain symlinks")
    if candidate.exists() and not candidate.is_dir():
        raise BackendError("The staging cache path must be a directory")
    if not dry_run:
        candidate.mkdir(parents=True, exist_ok=True)
    return candidate


def _require_signature_policy(
    operation: str,
    references: Sequence[SourceQualifiedReference],
    state: StateFingerprint,
) -> None:
    if operation not in {"install", "upgrade"}:
        return
    if not state.keyring_ready:
        raise BackendError("A ready pacman package-signing keyring is required")
    policies: Mapping[str, RepositorySignaturePolicy] = {
        policy.repository: policy for policy in state.signature_policies
    }
    required_repositories = set(state.repository_order)
    required_repositories.update(reference.repository for reference in references)
    for repository in sorted(required_repositories):
        policy = policies.get(repository)
        if (
            policy is None
            or not policy.package_required
            or not policy.package_trusted_only
            or any("trustall" in token.casefold() for token in policy.effective_siglevel)
            or any("never" in token.casefold() for token in policy.effective_siglevel)
        ):
            raise BackendError(
                f"Repository {repository!r} does not require trusted package signatures"
            )


class PacmanBackend:
    def __init__(self, *, dry_run: bool = False, assume_yes: bool = False) -> None:
        self.runner = Runner(dry_run=dry_run)
        self.assume_yes = assume_yes
        self.pacman_config = Path("/etc/pacman.conf")
        self.sync_database_root = Path("/var/lib/pacman/sync")
        self.keyring_root = Path("/etc/pacman.d/gnupg")
        self._reference_resolver = InstallReferenceResolver(
            blackarch=bundled_catalog(),
            arch=bundled_arch_catalog(),
        )

    @property
    def dry_run(self) -> bool:
        return self.runner.dry_run

    def configure_reference_resolver(
        self, resolver: InstallReferenceResolver
    ) -> None:
        if not isinstance(resolver, InstallReferenceResolver):
            raise BackendError("A complete install reference resolver is required")
        self._reference_resolver = resolver

    def resolve_references(
        self, references: Sequence[str]
    ) -> tuple[SourceQualifiedReference, ...]:
        try:
            return self._reference_resolver.resolve_many(references)
        except RuntimeError as exc:
            raise BackendError(str(exc)) from exc

    def operation_targets(
        self,
        operation: str,
        references: Sequence[SourceQualifiedReference],
    ) -> tuple[str, ...]:
        if operation not in {"install", "remove", "upgrade", "refresh"}:
            raise BackendError(f"Unsupported package operation: {operation!r}")
        if operation == "refresh":
            if references:
                raise BackendError("Repository refresh does not accept packages")
            return ()
        if operation == "upgrade" and not references:
            return ()
        if not references:
            raise BackendError(f"{operation} requires at least one package")
        if operation == "remove":
            names = tuple(reference.name for reference in references)
            if len(names) != len(set(names)):
                raise BackendError(
                    "Two source identities resolve to the same installed package name"
                )
            return names
        return tuple(reference.package_target for reference in references)

    def _transaction_argv(
        self,
        operation: str,
        targets: Sequence[str],
        *,
        purge: bool = False,
        mode: str,
    ) -> list[str]:
        if mode not in {"print", "apply"}:
            raise BackendError(f"Unsupported transaction mode: {mode!r}")
        if operation == "refresh":
            if targets or purge or mode != "apply":
                raise BackendError("Repository refresh has one apply-only command")
            return ["pacman", "-Sy", "--noconfirm"]
        if operation not in {"install", "remove", "upgrade"}:
            raise BackendError(f"Unsupported package operation: {operation!r}")
        if purge and operation != "remove":
            raise BackendError("purge is valid only for remove operations")
        if operation == "upgrade" and not targets:
            return (
                ["pacman", "-Sup", "--print-format", PACMAN_PLAN_FORMAT]
                if mode == "print"
                else ["pacman", "-Su", "--noconfirm"]
            )
        if operation in {"install", "upgrade"}:
            packages = validate_package_targets(targets)
            if mode == "print":
                return [
                    "pacman",
                    "-Sp",
                    "--needed",
                    "--print-format",
                    PACMAN_PLAN_FORMAT,
                    "--",
                    *packages,
                ]
            return [
                "pacman",
                "-S",
                "--needed",
                "--noconfirm",
                "--",
                *packages,
            ]
        packages = validate_package_names(targets)
        if mode == "print":
            return [
                "pacman",
                "-Rnsp" if purge else "-Rp",
                "--print-format",
                PACMAN_PLAN_FORMAT,
                "--",
                *packages,
            ]
        return [
            "pacman",
            "-Rns" if purge else "-R",
            "--noconfirm",
            "--",
            *packages,
        ]

    def plan_evidence(
        self,
        operation: str,
        targets: Sequence[str],
        *,
        purge: bool = False,
    ) -> dict[str, object]:
        if operation == "refresh":
            if targets or purge:
                raise BackendError("Repository refresh does not accept targets")
            return {
                "packages": [],
                "warnings": [
                    "Repository databases will change; packages will not"
                ],
            }
        self.require_supported()
        argv = self._transaction_argv(
            operation,
            targets,
            purge=purge,
            mode="print",
        )
        result = self.runner.run(argv, capture=True, mutating=False)
        if result.returncode != 0:
            raise BackendError(result.stderr.strip() or "pacman planning failed")
        return _parse_plan_evidence(result.stdout, operation)

    def state_fingerprint(self) -> dict[str, object]:
        return _fingerprint_pacman_state(
            self.pacman_config,
            self.sync_database_root,
            self.keyring_root,
        )

    def require_signature_policy(
        self,
        operation: str,
        references: Sequence[SourceQualifiedReference],
        state: StateFingerprint,
    ) -> None:
        _require_signature_policy(operation, references, state)

    def stage(self, targets: Sequence[str], cache_dir: Path) -> CommandResult:
        contained = _validated_cache_dir(cache_dir, dry_run=self.dry_run)
        packages = validate_package_targets(targets)
        argv = [
            "pacman",
            "-Sw",
            "--downloadonly",
            "--needed",
            "--noconfirm",
            "--cachedir",
            str(contained),
            "--",
            *packages,
        ]
        self.require_supported()
        return self.runner.run(self._privileged(argv), tee=True, mutating=True)

    def transaction_argv(
        self,
        operation: str,
        targets: Sequence[str],
        *,
        purge: bool = False,
    ) -> tuple[str, ...]:
        return tuple(
            self._transaction_argv(
                operation,
                targets,
                purge=purge,
                mode="apply",
            )
        )

    def apply_transaction(
        self,
        operation: str,
        targets: Sequence[str],
        *,
        purge: bool = False,
    ) -> CommandResult:
        argv = self.transaction_argv(operation, targets, purge=purge)
        self.require_supported()
        return self.runner.run(self._privileged(argv), tee=True, mutating=True)

    @property
    def supported(self) -> bool:
        from .platform_support import native_supported

        return native_supported()

    @property
    def repo_enabled(self) -> bool:
        return self._config_has_repository(Path("/etc/pacman.conf"), "blackarch")

    def _config_has_repository(
        self,
        path: Path,
        repository: str,
        visited: set[Path] | None = None,
    ) -> bool:
        visited = visited or set()
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        if resolved in visited:
            return False
        visited.add(resolved)
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        for raw_line in text.splitlines():
            line = raw_line.split("#", 1)[0].strip()
            if not line:
                continue
            if line.casefold() == f"[{repository.casefold()}]":
                return True
            match = re.fullmatch(r"Include\s*=\s*(.+)", line, re.IGNORECASE)
            if match:
                for included in glob.glob(match.group(1).strip()):
                    if self._config_has_repository(Path(included), repository, visited):
                        return True
        return False

    def require_supported(self) -> None:
        if not self.supported:
            raise BackendError(
                "Package operations require Arch Linux or BlackArch with pacman available"
            )

    def _privileged(self, args: Sequence[str]) -> list[str]:
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            return list(args)
        if shutil.which("sudo") is None:
            raise BackendError("sudo is required for this package operation")
        return ["sudo", *args]

    def available_packages(self) -> dict[str, str]:
        self.require_supported()
        result = self.runner.run(
            ["pacman", "-Sl", "blackarch"], capture=True, timeout=120
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise BackendError(
                f"Unable to read the BlackArch package database: {detail}"
            )
        packages: dict[str, str] = {}
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 3:
                packages[parts[1]] = parts[2]
        return packages

    def installed_packages(self) -> dict[str, str]:
        self.require_supported()
        result = self.runner.run(["pacman", "-Q"], capture=True, timeout=120)
        if result.returncode != 0:
            raise BackendError(
                (result.stderr or "Unable to query installed packages").strip()
            )
        packages: dict[str, str] = {}
        for line in result.stdout.splitlines():
            parts = line.split(maxsplit=1)
            if len(parts) == 2:
                packages[parts[0]] = parts[1]
        return packages

    def package_executables(
        self, package: str
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        validate_package_names([package])
        result = self.runner.run(["pacman", "-Ql", package], capture=True, timeout=60)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise BackendError(
                f"Unable to inspect installed package {package}: {detail}"
            )
        declared: list[str] = []
        missing: list[str] = []
        for line in result.stdout.splitlines():
            parts = line.split(maxsplit=1)
            if len(parts) != 2:
                continue
            path = parts[1]
            if not path.startswith("/usr/bin/") or path.endswith("/"):
                continue
            declared.append(path)
            candidate = Path(path)
            if not candidate.exists() or not os.access(candidate, os.X_OK):
                missing.append(path)
        return tuple(sorted(set(declared))), tuple(sorted(set(missing)))

    def plan_metadata(
        self,
        operation: str,
        requested: Sequence[str],
    ) -> dict[str, object]:
        """Return read-only pacman transaction metadata when it is available."""

        names = (
            validate_package_names([value.split("/", 1)[-1] for value in requested])
            if requested
            else []
        )
        if operation == "remove":
            installed = self.installed_packages()
            return {
                "packages": {
                    name: {
                        "name": name,
                        "installed_version": installed[name],
                    }
                    for name in names
                    if name in installed
                },
                "download_size_bytes": 0,
                "warnings": [
                    "Freed disk space is advisory; pacman decides dependency removals."
                ],
            }
        if operation == "upgrade" and not requested:
            return {
                "warnings": [
                    "A full-system upgrade is resolved by pacman immediately before execution."
                ]
            }
        self.require_supported()
        format_value = "%n\t%v\t%r\t%s"
        result = self.runner.run(
            [
                "pacman",
                "-Sp",
                "--print-format",
                format_value,
                "--",
                *requested,
            ],
            capture=True,
            timeout=180,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            return {
                "warnings": [
                    f"pacman could not resolve full transaction metadata: {detail}"
                ]
            }
        packages: dict[str, object] = {}
        for line in result.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) != 4:
                continue
            name, version, repository, size_value = parts
            try:
                size = int(size_value)
            except ValueError:
                size = None
            packages[name] = {
                "name": name,
                "version": version,
                "repository": repository,
                "download_size_bytes": size,
            }
        dependencies = sorted(set(packages) - set(names))
        return {
            "packages": packages,
            "dependencies": dependencies,
            "warnings": [
                (
                    "Installed-size and conflict details are unavailable in pacman's "
                    "portable print format; pacman remains the final authority."
                )
            ],
        }

    def install(self, names: Sequence[str]) -> CommandResult:
        packages = validate_package_targets(names)
        args = ["pacman", "-S", "--needed"]
        if self.assume_yes:
            args.append("--noconfirm")
        args.extend(["--", *packages])
        self.require_supported()
        return self.runner.run(self._privileged(args), mutating=True, tee=True)

    def remove(self, names: Sequence[str], *, purge: bool = False) -> CommandResult:
        packages = validate_package_names(names)
        args = ["pacman", "-Rns" if purge else "-R"]
        if self.assume_yes:
            args.append("--noconfirm")
        args.extend(["--", *packages])
        self.require_supported()
        return self.runner.run(self._privileged(args), mutating=True, tee=True)

    def upgrade(self, names: Sequence[str] = ()) -> CommandResult:
        packages = validate_package_targets(names) if names else []
        args = ["pacman", "-Syu" if not packages else "-S"]
        if packages:
            args.append("--needed")
        if self.assume_yes:
            args.append("--noconfirm")
        if packages:
            args.extend(["--", *packages])
        self.require_supported()
        return self.runner.run(self._privileged(args), mutating=True, tee=True)

    def download_strap(
        self,
        *,
        reviewed_sha256: str | None = None,
    ) -> tuple[Path, str, str, bool]:
        request = urllib.request.Request(
            BLACKARCH_STRAP_URL,
            headers={"User-Agent": f"BlackForge/{__version__} repository setup"},
        )
        try:
            with urllib.request.urlopen(request, timeout=45) as response:
                final_url = response.geturl()
                final = urllib.parse.urlsplit(final_url)
                if (
                    final.scheme != "https"
                    or (final.hostname or "").casefold()
                    not in {"blackarch.org", "www.blackarch.org"}
                    or final.username
                    or final.password
                ):
                    raise BackendError(f"Refusing untrusted setup script: {final_url}")
                data = response.read(MAX_STRAP_BYTES + 1)
        except OSError as exc:
            raise BackendError(
                f"Unable to download the official setup script: {exc}"
            ) from exc
        if len(data) > MAX_STRAP_BYTES:
            raise BackendError("Official setup script exceeded the 1 MiB safety limit")
        if not data.startswith(b"#!/"):
            raise BackendError("Downloaded setup script does not have a shebang")
        sha1 = hashlib.sha1(data).hexdigest()
        sha256 = hashlib.sha256(data).hexdigest()
        checksum_matched = sha1 == EXPECTED_STRAP_SHA1 and sha256 == EXPECTED_STRAP_SHA256
        if reviewed_sha256 is not None and not re.fullmatch(
            r"[0-9a-fA-F]{64}", reviewed_sha256
        ):
            raise BackendError(
                "--strap-sha256 must be exactly 64 hexadecimal characters"
            )
        reviewed_matches = (
            reviewed_sha256 is not None and reviewed_sha256.casefold() == sha256
        )
        if reviewed_sha256 is not None and not reviewed_matches:
            raise BackendError("Setup script differs from the explicitly reviewed --strap-sha256")
        if not checksum_matched and not reviewed_matches:
            raise BackendError(
                "The official setup script no longer matches BlackForge's pinned "
                f"checksums (expected SHA-256 {EXPECTED_STRAP_SHA256}, got {sha256}). Review the "
                "downloaded script and rerun with "
                f"`--strap-sha256 {sha256}` only if you trust that exact file."
            )
        descriptor, raw_path = tempfile.mkstemp(
            prefix="blackforge-strap-", suffix=".sh"
        )
        path = Path(raw_path)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return path, sha256, sha1, checksum_matched

    def enable_repo(self, script: Path) -> CommandResult:
        self.require_supported()
        if not script.is_file():
            raise BackendError(f"Setup script does not exist: {script}")
        return self.runner.run(
            self._privileged(["bash", str(script)]),
            mutating=True,
        )

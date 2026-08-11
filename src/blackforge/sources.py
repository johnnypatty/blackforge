from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from enum import Enum
from functools import lru_cache
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .catalog import Catalog

ARCH_CATALOG_SCHEMA_VERSION = 1
ARCH_SOURCE_ID = "official-arch"
ARCH_SOURCE_LABEL = "Official Arch Linux repositories (curated)"
OFFICIAL_ARCH_REPOSITORIES = frozenset({"core", "extra", "multilib"})
SUPPORTED_ARCHITECTURES = frozenset({"any", "x86_64"})
OFFICIAL_ARCH_METADATA_ENDPOINT = "https://archlinux.org/packages/search/json/"
V05_ARCH_TOOLS = (
    "aircrack-ng",
    "arch-audit",
    "hashcat",
    "john",
    "masscan",
    "nmap",
    "sqlmap",
    "tcpdump",
    "wireshark-cli",
    "wireshark-qt",
)
V06_ARCH_ADDITIONS = (
    "apparmor",
    "audit",
    "cargo-audit",
    "clamav",
    "gitleaks",
    "lynis",
    "trivy",
)

_PACKAGE_NAME = re.compile(r"^[a-z0-9][a-z0-9@._+:-]*$")
_REPOSITORY_NAME = re.compile(r"^[a-z][a-z0-9-]*$")
_CATEGORY_NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_COMMAND_NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9@._+:-]*$")


class SourceError(RuntimeError):
    pass


class TrustTier(str, Enum):
    BLACKARCH = "blackarch"
    OFFICIAL_ARCH = "official-arch"
    AUR_METADATA = "aur-metadata"


class InstallSource(str, Enum):
    BLACKARCH = "blackarch"
    OFFICIAL_ARCH = "official-arch"


def validate_source_shape(
    source: InstallSource,
    repository: str,
    name: str,
) -> None:
    """Validate a canonical install identity without granting installability."""

    validate_package_name(name)
    if source is InstallSource.BLACKARCH:
        if repository != "blackarch":
            raise SourceError("BlackArch package references must use blackarch")
        return
    if source is InstallSource.OFFICIAL_ARCH:
        validate_repository(repository)
        return
    raise SourceError(f"Unsupported install source: {source!r}")


@dataclass(frozen=True, slots=True)
class SourceQualifiedReference:
    source: InstallSource
    repository: str
    name: str

    def __post_init__(self) -> None:
        validate_source_shape(self.source, self.repository, self.name)

    @property
    def identity(self) -> str:
        if self.source is InstallSource.BLACKARCH:
            return f"blackarch:{self.name}"
        return f"arch:{self.repository}/{self.name}"

    @property
    def package_target(self) -> str:
        return f"{self.repository}/{self.name}"


def validate_package_name(name: str) -> str:
    """Return a safe Arch package name or raise ``SourceError``.

    Package names are ultimately passed to pacman as individual argv entries,
    never through a shell. This validation also rejects path-like or
    repository-qualified input so the repository is checked separately.
    """

    if not isinstance(name, str) or not _PACKAGE_NAME.fullmatch(name):
        raise SourceError(f"Unsafe or invalid package name: {name!r}")
    return name


def validate_repository(repository: str) -> str:
    if not isinstance(repository, str) or not _REPOSITORY_NAME.fullmatch(repository):
        raise SourceError(f"Unsafe or invalid repository name: {repository!r}")
    if repository not in OFFICIAL_ARCH_REPOSITORIES:
        allowed = ", ".join(sorted(OFFICIAL_ARCH_REPOSITORIES))
        raise SourceError(
            f"Repository {repository!r} is not an official supported Arch repository "
            f"({allowed})"
        )
    return repository


def _validate_https_url(value: str, *, field: str) -> str:
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.netloc or parts.username or parts.password:
        raise SourceError(f"{field} must be an HTTPS URL without credentials")
    return value


def _strings(
    value: object,
    *,
    field: str,
    pattern: re.Pattern[str],
) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise SourceError(f"{field} must be a non-empty list")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not pattern.fullmatch(item):
            raise SourceError(f"Invalid {field} entry: {item!r}")
        if item not in result:
            result.append(item)
    return tuple(result)


@dataclass(frozen=True, slots=True)
class ArchTool:
    """A reviewed security tool from an official Arch Linux repository.

    This is deliberately distinct from a BlackArch catalog entry. BlackForge
    does not mirror or vendor the program; pacman installs the signed package
    from Arch's configured official repository.
    """

    name: str
    version: str
    description: str
    repository: str
    architecture: str
    website: str
    official_url: str
    categories: tuple[str, ...]
    commands: tuple[str, ...]
    source: str = ARCH_SOURCE_ID

    def __post_init__(self) -> None:
        validate_package_name(self.name)
        validate_repository(self.repository)
        if self.architecture not in SUPPORTED_ARCHITECTURES:
            raise SourceError(
                f"Unsupported package architecture: {self.architecture!r}"
            )
        if not self.version.strip():
            raise SourceError(f"Package {self.name!r} has no version")
        if not self.description.strip():
            raise SourceError(f"Package {self.name!r} has no description")
        _validate_https_url(self.website, field="website")
        _validate_https_url(self.official_url, field="official_url")
        if not self.categories:
            raise SourceError(f"Package {self.name!r} has no categories")
        for category in self.categories:
            if not _CATEGORY_NAME.fullmatch(category):
                raise SourceError(f"Invalid category: {category!r}")
        if not self.commands:
            raise SourceError(f"Package {self.name!r} has no documented commands")
        for command in self.commands:
            if not _COMMAND_NAME.fullmatch(command):
                raise SourceError(f"Invalid command name: {command!r}")
        if self.source != ARCH_SOURCE_ID:
            raise SourceError(f"Unsupported source identifier: {self.source!r}")

    @property
    def id(self) -> str:
        return f"arch:{self.repository}/{self.name}"

    @property
    def package_target(self) -> str:
        """Return the explicitly qualified pacman sync target."""

        return f"{self.repository}/{self.name}"

    @property
    def source_label(self) -> str:
        return ARCH_SOURCE_LABEL

    def to_dict(self) -> dict[str, object]:
        value = asdict(self)
        value["categories"] = list(self.categories)
        value["commands"] = list(self.commands)
        value["id"] = self.id
        value["package_target"] = self.package_target
        value["source_label"] = self.source_label
        return value

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> ArchTool:
        try:
            categories = _strings(
                value.get("categories"),
                field="categories",
                pattern=_CATEGORY_NAME,
            )
            commands = _strings(
                value.get("commands"),
                field="commands",
                pattern=_COMMAND_NAME,
            )
            return cls(
                name=str(value["name"]),
                version=str(value["version"]),
                description=str(value["description"]),
                repository=str(value["repository"]),
                architecture=str(value["architecture"]),
                website=str(value["website"]),
                official_url=str(value["official_url"]),
                categories=categories,
                commands=commands,
                source=str(value.get("source", ARCH_SOURCE_ID)),
            )
        except KeyError as exc:
            raise SourceError(f"Arch tool is missing field {exc.args[0]!r}") from exc


@dataclass(frozen=True, slots=True)
class ReviewedArchSeed:
    name: str
    categories: tuple[str, ...]
    commands: tuple[str, ...]
    website: str

    def __post_init__(self) -> None:
        validate_package_name(self.name)
        if not self.categories:
            raise SourceError(f"Review {self.name!r} has no categories")
        if not self.commands:
            raise SourceError(f"Review {self.name!r} has no commands")
        for category in self.categories:
            if not _CATEGORY_NAME.fullmatch(category):
                raise SourceError(f"Invalid review category: {category!r}")
        for command in self.commands:
            if not _COMMAND_NAME.fullmatch(command):
                raise SourceError(f"Invalid review command: {command!r}")
        _validate_https_url(self.website, field="review website")


@dataclass(frozen=True, slots=True)
class ArchToolCatalog:
    tools: tuple[ArchTool, ...]
    source: str
    fetched_at: str
    label: str = ARCH_SOURCE_LABEL

    def __post_init__(self) -> None:
        if self.label != ARCH_SOURCE_LABEL:
            raise SourceError("The curated source must retain its official Arch label")
        names = [tool.name for tool in self.tools]
        if len(names) != len(set(names)):
            raise SourceError("Curated Arch catalog contains duplicate package names")
        ids = [tool.id for tool in self.tools]
        if len(ids) != len(set(ids)):
            raise SourceError("Curated Arch catalog contains duplicate package IDs")
        if (
            tuple(sorted(self.tools, key=lambda tool: tool.name.casefold()))
            != self.tools
        ):
            raise SourceError("Curated Arch catalog must be sorted by package name")
        _validate_https_url(self.source, field="catalog source")

    @property
    def by_name(self) -> dict[str, ArchTool]:
        return {tool.name: tool for tool in self.tools}

    @property
    def categories(self) -> dict[str, tuple[ArchTool, ...]]:
        result: dict[str, list[ArchTool]] = {}
        for tool in self.tools:
            for category in tool.categories:
                result.setdefault(category, []).append(tool)
        return {category: tuple(tools) for category, tools in sorted(result.items())}

    def search(
        self,
        query: str = "",
        *,
        category: str | None = None,
    ) -> list[ArchTool]:
        if category is not None and not _CATEGORY_NAME.fullmatch(category):
            raise SourceError(f"Invalid category: {category!r}")
        candidates = self.categories.get(category, ()) if category else self.tools
        terms = [term.casefold() for term in re.findall(r"[\w.+-]+", query)]
        ranked: list[tuple[int, str, ArchTool]] = []
        for tool in candidates:
            name = tool.name.casefold()
            haystack = " ".join(
                (tool.name, tool.description, *tool.categories, *tool.commands)
            ).casefold()
            if terms and not all(term in haystack for term in terms):
                continue
            score = sum(
                100
                if term == name
                else 50
                if name.startswith(term)
                else 20
                if term in name
                else 1
                for term in terms
            )
            ranked.append((-score, name, tool))
        ranked.sort(key=lambda item: (item[0], item[1]))
        return [tool for _, _, tool in ranked]

    def resolve(self, reference: str) -> ArchTool:
        repository, name = parse_arch_reference(reference)
        tool = self.by_name.get(name)
        if tool is None:
            raise SourceError(f"Unknown curated official Arch package: {name}")
        if repository is not None and repository != tool.repository:
            raise SourceError(
                f"{name} is curated from {tool.repository}, not {repository}"
            )
        return tool

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": ARCH_CATALOG_SCHEMA_VERSION,
            "source": self.source,
            "fetched_at": self.fetched_at,
            "label": self.label,
            "tool_count": len(self.tools),
            "tools": [
                {
                    "name": tool.name,
                    "version": tool.version,
                    "description": tool.description,
                    "repository": tool.repository,
                    "architecture": tool.architecture,
                    "website": tool.website,
                    "official_url": tool.official_url,
                    "categories": list(tool.categories),
                    "commands": list(tool.commands),
                }
                for tool in self.tools
            ],
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> ArchToolCatalog:
        if value.get("schema_version") != ARCH_CATALOG_SCHEMA_VERSION:
            raise SourceError(
                f"Unsupported curated Arch catalog schema: "
                f"{value.get('schema_version')!r}"
            )
        raw_tools = value.get("tools")
        if not isinstance(raw_tools, list):
            raise SourceError("Curated Arch catalog has no tools list")
        tools = tuple(
            sorted(
                (
                    ArchTool.from_dict(item)
                    for item in raw_tools
                    if isinstance(item, dict)
                ),
                key=lambda tool: tool.name.casefold(),
            )
        )
        declared_count = value.get("tool_count")
        if declared_count is not None and int(declared_count) != len(tools):
            raise SourceError(
                f"Curated Arch catalog count mismatch: declared {declared_count}, "
                f"parsed {len(tools)}"
            )
        return cls(
            tools=tools,
            source=str(value.get("source", "")),
            fetched_at=str(value.get("fetched_at", "")),
            label=str(value.get("label", "")),
        )


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _normalized_project_url(value: str) -> str:
    parts = urlsplit(_validate_https_url(value, field="project URL"))
    host = (parts.hostname or "").casefold()
    port = f":{parts.port}" if parts.port and parts.port != 443 else ""
    path = re.sub(r"/+", "/", parts.path).rstrip("/")
    if path.casefold().endswith(".git"):
        path = path[:-4]
    return f"https://{host}{port}{path.casefold()}"


def load_official_arch_reviews(
    path: Path | None = None,
) -> dict[str, ReviewedArchSeed]:
    location = path or Path(__file__).resolve().parents[2] / "catalog" / "official_arch_reviews.json"
    try:
        value = json.loads(location.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SourceError(f"Unable to read official-Arch reviews {location}: {exc}") from exc
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        raise SourceError("Unsupported official-Arch review schema")
    raw_reviews = value.get("reviews")
    if not isinstance(raw_reviews, list):
        raise SourceError("Official-Arch reviews must be a list")
    result: dict[str, ReviewedArchSeed] = {}
    for raw in raw_reviews:
        if not isinstance(raw, dict):
            raise SourceError("Official-Arch review entries must be objects")
        try:
            seed = ReviewedArchSeed(
                name=str(raw["name"]),
                categories=_strings(
                    raw.get("categories"), field="review categories", pattern=_CATEGORY_NAME
                ),
                commands=_strings(
                    raw.get("commands"), field="review commands", pattern=_COMMAND_NAME
                ),
                website=str(raw["website"]),
            )
        except KeyError as exc:
            raise SourceError(f"Official-Arch review is missing {exc.args[0]!r}") from exc
        if seed.name in result:
            raise SourceError(f"Duplicate official-Arch review: {seed.name}")
        result[seed.name] = seed
    if tuple(result) != V06_ARCH_ADDITIONS:
        raise SourceError("Official-Arch review keys must be the exact approved seven")
    return result


def load_official_arch_metadata(path: Path) -> dict[str, dict[str, object]]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SourceError(f"Unable to read official Arch metadata {path}: {exc}") from exc
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        raise SourceError("Unsupported official Arch metadata schema")
    if value.get("endpoint") != OFFICIAL_ARCH_METADATA_ENDPOINT:
        raise SourceError("Official Arch metadata endpoint is not trusted")
    packages = value.get("packages")
    if not isinstance(packages, list):
        raise SourceError("Official Arch metadata packages must be a list")
    digest = hashlib.sha256(_canonical_json(packages)).hexdigest()
    if value.get("response_sha256") != digest:
        raise SourceError("Official Arch metadata response digest mismatch")
    result: dict[str, dict[str, object]] = {}
    for item in packages:
        if not isinstance(item, dict):
            raise SourceError("Official Arch package metadata must be objects")
        name = str(item.get("pkgname", ""))
        validate_package_name(name)
        if name in result:
            raise SourceError(f"Duplicate official Arch metadata: {name}")
        result[name] = dict(item)
    if tuple(result) != V06_ARCH_ADDITIONS:
        raise SourceError("Official Arch metadata must contain the exact approved seven")
    return result


def require_official_package(
    package_metadata: Mapping[str, Mapping[str, object]],
    name: str,
) -> Mapping[str, object]:
    metadata = package_metadata.get(name)
    if metadata is None or str(metadata.get("pkgname", "")) != name:
        raise SourceError(f"Missing exact official Arch package metadata for {name}")
    repository = str(metadata.get("repo", "")).casefold()
    architecture = str(metadata.get("arch", ""))
    validate_repository(repository)
    if architecture not in SUPPORTED_ARCHITECTURES:
        raise SourceError(f"Unsupported package architecture: {architecture!r}")
    for field in ("pkgver", "pkgrel", "pkgdesc", "url"):
        if not str(metadata.get(field, "")).strip():
            raise SourceError(f"Official Arch package {name!r} has no {field}")
    _validate_https_url(str(metadata["url"]), field="official project URL")
    return metadata


def arch_tool_from_review(
    seed: ReviewedArchSeed,
    metadata: Mapping[str, object],
) -> ArchTool:
    value = require_official_package({seed.name: metadata}, seed.name)
    repository = str(value["repo"]).casefold()
    architecture = str(value["arch"])
    epoch = int(value.get("epoch", 0) or 0)
    release = f"{value['pkgver']}-{value['pkgrel']}"
    version = f"{epoch}:{release}" if epoch else release
    if _normalized_project_url(seed.website) != _normalized_project_url(str(value["url"])):
        raise SourceError(f"Reviewed project URL drift for {seed.name}")
    return ArchTool(
        name=seed.name,
        version=version,
        description=str(value["pkgdesc"]),
        repository=repository,
        architecture=architecture,
        website=seed.website,
        official_url=(
            f"https://archlinux.org/packages/{repository}/{architecture}/{seed.name}/"
        ),
        categories=seed.categories,
        commands=seed.commands,
    )


def validate_arch_additions(
    additions: Iterable[ArchTool],
    *,
    blackarch: Catalog,
) -> None:
    values = tuple(additions)
    if tuple(tool.name for tool in values) != V06_ARCH_ADDITIONS:
        raise SourceError("Official-Arch additions must be the exact approved seven")
    blackarch_urls = {
        _normalized_project_url(tool.website)
        for tool in blackarch.tools
        if tool.website.startswith("https://")
    }
    for tool in values:
        if tool.name in blackarch.by_name:
            raise SourceError(f"Official-Arch addition duplicates BlackArch name: {tool.name}")
        if _normalized_project_url(tool.website) in blackarch_urls:
            raise SourceError(
                f"Official-Arch addition duplicates a BlackArch project URL: {tool.name}"
            )


def build_arch_catalog(
    *,
    existing: ArchToolCatalog,
    reviews: Mapping[str, ReviewedArchSeed],
    package_metadata: Mapping[str, Mapping[str, object]],
    blackarch: Catalog,
    fetched_at: str,
) -> ArchToolCatalog:
    if tuple(reviews) != V06_ARCH_ADDITIONS:
        raise SourceError("Official-Arch review keys must be the exact approved seven")
    if tuple(package_metadata) != V06_ARCH_ADDITIONS:
        raise SourceError("Official Arch metadata must contain the exact approved seven")
    retained = {
        tool.name: tool
        for tool in existing.tools
        if tool.name not in V06_ARCH_ADDITIONS
    }
    if tuple(sorted(retained)) != V05_ARCH_TOOLS:
        raise SourceError("Official-Arch baseline is not the exact v0.5 ten")
    additions = tuple(
        arch_tool_from_review(reviews[name], require_official_package(package_metadata, name))
        for name in V06_ARCH_ADDITIONS
    )
    validate_arch_additions(additions, blackarch=blackarch)
    merged = dict(retained)
    merged.update({tool.name: tool for tool in additions})
    return ArchToolCatalog(
        tools=tuple(merged[name] for name in sorted(merged)),
        source=existing.source,
        fetched_at=fetched_at,
        label=existing.label,
    )


def parse_arch_reference(reference: str) -> tuple[str | None, str]:
    """Parse ``name``, ``repo/name``, or ``arch:repo/name`` safely."""

    if not isinstance(reference, str) or not reference:
        raise SourceError("Package reference cannot be empty")
    candidate = reference
    if candidate.startswith("arch:"):
        candidate = candidate.removeprefix("arch:")
    elif ":" in candidate and "/" in candidate:
        raise SourceError(f"Unsupported package source in reference: {reference!r}")
    if candidate.count("/") > 1:
        raise SourceError(f"Invalid package reference: {reference!r}")
    if "/" not in candidate:
        return None, validate_package_name(candidate)
    repository, name = candidate.split("/", maxsplit=1)
    return validate_repository(repository), validate_package_name(name)


def parse_source_qualified_reference(reference: str) -> SourceQualifiedReference:
    """Parse one canonical repository-qualified install reference.

    This validates only the reference shape. Use ``resolve_install_reference``
    before installation to prove that the package is in a reviewed catalog.
    """

    if not isinstance(reference, str) or not reference:
        raise SourceError("Package reference cannot be empty")
    if reference.startswith("blackarch:"):
        name = reference.removeprefix("blackarch:")
        if not name or "/" in name:
            raise SourceError(f"Invalid BlackArch package reference: {reference!r}")
        return SourceQualifiedReference(
            source=InstallSource.BLACKARCH,
            repository="blackarch",
            name=validate_package_name(name),
        )
    if reference.startswith("arch:"):
        candidate = reference.removeprefix("arch:")
        if candidate.count("/") != 1:
            raise SourceError(f"Invalid official Arch package reference: {reference!r}")
        repository, name = candidate.split("/", maxsplit=1)
        return SourceQualifiedReference(
            source=InstallSource.OFFICIAL_ARCH,
            repository=validate_repository(repository),
            name=validate_package_name(name),
        )
    raise SourceError(
        "Install references must be source-qualified as blackarch:name or "
        "arch:repository/name"
    )


def resolve_install_reference(
    reference: str,
    *,
    blackarch: Catalog,
    arch: ArchToolCatalog,
    allow_legacy_bare_blackarch: bool = False,
) -> SourceQualifiedReference:
    """Resolve a reference against both reviewed catalogs, failing closed."""

    if (
        allow_legacy_bare_blackarch
        and isinstance(reference, str)
        and ":" not in reference
        and "/" not in reference
    ):
        name = validate_package_name(reference)
        in_blackarch = name in blackarch.by_name
        in_arch = name in arch.by_name
        if in_blackarch and in_arch:
            raise SourceError(
                f"Legacy bare package name {name!r} is ambiguous across sources"
            )
        if not in_blackarch:
            raise SourceError(f"Unknown reviewed BlackArch package: {name}")
        return SourceQualifiedReference(
            source=InstallSource.BLACKARCH,
            repository="blackarch",
            name=name,
        )

    value = parse_source_qualified_reference(reference)
    if value.source is InstallSource.BLACKARCH:
        if value.name not in blackarch.by_name:
            raise SourceError(f"Unknown reviewed BlackArch package: {value.name}")
        return value

    tool = arch.by_name.get(value.name)
    if tool is None or tool.repository != value.repository:
        raise SourceError(
            f"Unknown reviewed official Arch package: {value.repository}/{value.name}"
        )
    return value


def validate_install_references(
    references: Iterable[str],
    *,
    blackarch: Catalog,
    arch: ArchToolCatalog,
    allow_legacy_bare_blackarch: bool = False,
) -> tuple[SourceQualifiedReference, ...]:
    resolved = tuple(
        resolve_install_reference(
            value,
            blackarch=blackarch,
            arch=arch,
            allow_legacy_bare_blackarch=allow_legacy_bare_blackarch,
        )
        for value in references
    )
    if not resolved:
        raise SourceError("At least one install package reference is required")
    by_identity = {item.identity: item for item in resolved}
    return tuple(by_identity[key] for key in sorted(by_identity))


@dataclass(frozen=True, slots=True)
class InstallReferenceResolver:
    blackarch: Catalog
    arch: ArchToolCatalog

    def resolve_many(
        self,
        references: Iterable[str],
        *,
        allow_legacy_bare_blackarch: bool = False,
    ) -> tuple[SourceQualifiedReference, ...]:
        return validate_install_references(
            references,
            blackarch=self.blackarch,
            arch=self.arch,
            allow_legacy_bare_blackarch=allow_legacy_bare_blackarch,
        )


def read_arch_catalog(path: Path) -> ArchToolCatalog:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SourceError(f"Unable to read curated Arch catalog {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise SourceError("Curated Arch catalog root must be an object")
    return ArchToolCatalog.from_dict(value)


@lru_cache(maxsize=1)
def bundled_arch_catalog() -> ArchToolCatalog:
    location = resources.files("blackforge").joinpath("data/arch_tools.json")
    try:
        value = json.loads(location.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SourceError(f"Bundled curated Arch catalog is unreadable: {exc}") from exc
    if not isinstance(value, dict):
        raise SourceError("Bundled curated Arch catalog root must be an object")
    return ArchToolCatalog.from_dict(value)


def list_arch_tools(
    *,
    query: str = "",
    category: str | None = None,
    catalog: ArchToolCatalog | None = None,
) -> list[ArchTool]:
    return (catalog or bundled_arch_catalog()).search(query, category=category)


def resolve_arch_tool(
    reference: str,
    *,
    catalog: ArchToolCatalog | None = None,
) -> ArchTool:
    return (catalog or bundled_arch_catalog()).resolve(reference)


def resolve_arch_tools(
    references: Iterable[str],
    *,
    catalog: ArchToolCatalog | None = None,
) -> list[ArchTool]:
    source = catalog or bundled_arch_catalog()
    result: list[ArchTool] = []
    seen: set[str] = set()
    for reference in references:
        tool = source.resolve(reference)
        if tool.id not in seen:
            result.append(tool)
            seen.add(tool.id)
    if not result:
        raise SourceError("At least one official Arch package is required")
    return result


def is_curated_arch_tool(
    name: str,
    *,
    catalog: ArchToolCatalog | None = None,
) -> bool:
    try:
        validate_package_name(name)
    except SourceError:
        return False
    return name in (catalog or bundled_arch_catalog()).by_name

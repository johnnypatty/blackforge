"""Strict, versioned, data-only community preset support."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from importlib import resources
from pathlib import Path
from typing import Any

from . import __version__
from .presets import Preset, PresetError, PresetPackage, validate_preset

COMMUNITY_SCHEMA_VERSION = 2
MAX_PRESET_BYTES = 64 * 1024
MAX_PACKAGES = 64
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
_TAG = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_AUTHOR = re.compile(r"^@[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
_SEMVER = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_REVIEW_SOURCE = re.compile(
    r"^https://github\.com/johnnypatty/blackforge/pull/[1-9][0-9]*$"
)
_LICENSES = frozenset({"CC0-1.0", "MIT"})
_CANONICAL_FIELDS = (
    "schema_version",
    "id",
    "version",
    "name",
    "description",
    "authors",
    "tags",
    "packages",
    "license",
    "reviewed",
    "compatibility",
    "review",
)


class CommunityPresetError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class PresetCompatibility:
    minimum_blackforge: str
    platform: str

    def __post_init__(self) -> None:
        if not _SEMVER.fullmatch(self.minimum_blackforge):
            raise CommunityPresetError("Preset minimum BlackForge version is invalid")
        if self.platform != "arch-linux":
            raise CommunityPresetError("Preset platform must be arch-linux")
        required = tuple(int(part) for part in self.minimum_blackforge.split("."))
        current = tuple(int(part) for part in __version__.split("."))
        if required > current:
            raise CommunityPresetError(
                f"Preset requires BlackForge {self.minimum_blackforge} or newer; "
                f"current version is {__version__}"
            )

    def to_dict(self) -> dict[str, str]:
        return {
            "minimum_blackforge": self.minimum_blackforge,
            "platform": self.platform,
        }


@dataclass(frozen=True, slots=True)
class PresetReview:
    reviewer: str
    reviewed_at: str
    source: str

    def __post_init__(self) -> None:
        if not _AUTHOR.fullmatch(self.reviewer):
            raise CommunityPresetError("Preset reviewer must be a GitHub handle")
        try:
            date.fromisoformat(self.reviewed_at)
        except ValueError as exc:
            raise CommunityPresetError("Preset review date is invalid") from exc
        if not _REVIEW_SOURCE.fullmatch(self.source):
            raise CommunityPresetError(
                "Preset review source must be a BlackForge pull request"
            )

    def to_dict(self) -> dict[str, str]:
        return {
            "reviewer": self.reviewer,
            "reviewed_at": self.reviewed_at,
            "source": self.source,
        }


def canonical_preset_payload(value: Mapping[str, object]) -> bytes:
    try:
        selected = {field: value[field] for field in _CANONICAL_FIELDS}
    except KeyError as exc:
        raise CommunityPresetError(
            f"Preset integrity input is missing {exc.args[0]!r}"
        ) from exc
    return json.dumps(
        selected,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def preset_digest(value: Mapping[str, object]) -> str:
    return hashlib.sha256(canonical_preset_payload(value)).hexdigest()


@dataclass(frozen=True, slots=True)
class CommunityPreset:
    schema_version: int
    id: str
    version: str
    name: str
    description: str
    authors: tuple[str, ...]
    tags: tuple[str, ...]
    packages: tuple[str, ...]
    license: str
    reviewed: bool
    compatibility: PresetCompatibility
    review: PresetReview | None
    integrity_sha256: str | None

    def __post_init__(self) -> None:
        if self.schema_version not in {1, COMMUNITY_SCHEMA_VERSION}:
            raise CommunityPresetError("Unsupported community preset schema")
        if not _ID.fullmatch(self.id):
            raise CommunityPresetError(f"Invalid community preset ID: {self.id!r}")
        if not _SEMVER.fullmatch(self.version):
            raise CommunityPresetError(f"Preset {self.id!r} version is invalid")
        if not self.name.strip() or len(self.name) > 80:
            raise CommunityPresetError(f"Preset {self.id!r} needs a short name")
        if not self.description.strip() or len(self.description) > 500:
            raise CommunityPresetError(f"Preset {self.id!r} needs a short description")
        if not self.authors or any(
            not _AUTHOR.fullmatch(value) for value in self.authors
        ):
            raise CommunityPresetError(
                f"Preset {self.id!r} authors must be GitHub handles such as @octocat"
            )
        if not self.tags or any(not _TAG.fullmatch(value) for value in self.tags):
            raise CommunityPresetError(f"Preset {self.id!r} has invalid tags")
        if not self.packages or len(self.packages) > MAX_PACKAGES:
            raise CommunityPresetError(
                f"Preset {self.id!r} must contain 1 to {MAX_PACKAGES} packages"
            )
        if len(self.packages) != len(set(self.packages)):
            raise CommunityPresetError(
                f"Preset {self.id!r} contains duplicate packages"
            )
        for reference in self.packages:
            if not (
                reference.startswith("blackarch:")
                or re.fullmatch(
                    r"arch:[a-z0-9][a-z0-9._-]*/[A-Za-z0-9@._+-]+", reference
                )
            ):
                raise CommunityPresetError(
                    f"Preset {self.id!r} contains an unqualified package: {reference!r}"
                )
        if self.license not in _LICENSES:
            raise CommunityPresetError(
                f"Preset {self.id!r} license must be one of {sorted(_LICENSES)}"
            )
        if self.schema_version == 2:
            if self.review is None or not self.reviewed:
                raise CommunityPresetError("Schema 2 release presets require review data")
            if not self.integrity_sha256 or not _SHA256.fullmatch(
                self.integrity_sha256
            ):
                raise CommunityPresetError("Schema 2 preset integrity is invalid")

    def as_preset(self) -> Preset:
        return Preset(
            id=self.id,
            name=self.name,
            description=self.description,
            packages=self.packages,
            categories=self.tags,
        )

    def resolved_packages(self) -> tuple[PresetPackage, ...]:
        try:
            return validate_preset(self.as_preset())
        except PresetError as exc:
            raise CommunityPresetError(str(exc)) from exc

    def to_dict(self) -> dict[str, object]:
        if self.schema_version == 1:
            return {
                "schema_version": 1,
                "id": self.id,
                "name": self.name,
                "description": self.description,
                "authors": list(self.authors),
                "tags": list(self.tags),
                "packages": list(self.packages),
                "license": self.license,
                "reviewed": self.reviewed,
            }
        return {
            "schema_version": 2,
            "id": self.id,
            "version": self.version,
            "name": self.name,
            "description": self.description,
            "authors": list(self.authors),
            "tags": list(self.tags),
            "packages": list(self.packages),
            "license": self.license,
            "reviewed": self.reviewed,
            "compatibility": self.compatibility.to_dict(),
            "review": self.review.to_dict() if self.review else None,
            "integrity": {"sha256": self.integrity_sha256},
        }

    @classmethod
    def from_dict(
        cls, value: Any, *, require_reviewed: bool = False
    ) -> CommunityPreset:
        if not isinstance(value, dict):
            raise CommunityPresetError("Community preset root must be an object")
        schema = value.get("schema_version")
        if schema == 1:
            if require_reviewed:
                raise CommunityPresetError(
                    "Release-reviewed presets must use community preset schema 2"
                )
            return _from_v1(value)
        if schema != COMMUNITY_SCHEMA_VERSION:
            raise CommunityPresetError("Unsupported or missing community preset schema")
        return _from_v2(value, require_reviewed=require_reviewed)


def _from_v1(value: Mapping[str, object]) -> CommunityPreset:
    allowed = {
        "schema_version",
        "id",
        "name",
        "description",
        "authors",
        "tags",
        "packages",
        "license",
        "reviewed",
    }
    unexpected = sorted(set(value) - allowed)
    if unexpected:
        raise CommunityPresetError(
            f"Community presets are data-only; unsupported fields: {unexpected}"
        )
    try:
        preset = CommunityPreset(
            schema_version=1,
            id=str(value["id"]),
            version="0.0.0",
            name=str(value["name"]),
            description=str(value["description"]),
            authors=tuple(value["authors"]),
            tags=tuple(value["tags"]),
            packages=tuple(value["packages"]),
            license=str(value["license"]),
            reviewed=False,
            compatibility=PresetCompatibility("0.4.0", "arch-linux"),
            review=None,
            integrity_sha256=None,
        )
    except (KeyError, TypeError) as exc:
        raise CommunityPresetError(f"Malformed community preset: {exc}") from exc
    preset.resolved_packages()
    return preset


def _mapping(value: object, field: str, keys: set[str]) -> Mapping[str, object]:
    if not isinstance(value, dict) or set(value) != keys:
        raise CommunityPresetError(f"Preset {field} has an invalid shape")
    return value


def _from_v2(
    value: Mapping[str, object], *, require_reviewed: bool
) -> CommunityPreset:
    allowed = {*_CANONICAL_FIELDS, "integrity"}
    unexpected = sorted(set(value) - allowed)
    if unexpected:
        raise CommunityPresetError(
            f"Community presets are data-only; unsupported fields: {unexpected}"
        )
    try:
        compatibility = _mapping(
            value["compatibility"],
            "compatibility",
            {"minimum_blackforge", "platform"},
        )
        review = _mapping(
            value["review"],
            "review",
            {"reviewer", "reviewed_at", "source"},
        )
        integrity = _mapping(value["integrity"], "integrity", {"sha256"})
        actual_digest = str(integrity["sha256"])
        expected_digest = preset_digest(value)
        if actual_digest != expected_digest:
            raise CommunityPresetError(
                "Community preset integrity SHA-256 does not match its content"
            )
        preset = CommunityPreset(
            schema_version=2,
            id=str(value["id"]),
            version=str(value["version"]),
            name=str(value["name"]),
            description=str(value["description"]),
            authors=tuple(value["authors"]),
            tags=tuple(value["tags"]),
            packages=tuple(value["packages"]),
            license=str(value["license"]),
            reviewed=value.get("reviewed") is True,
            compatibility=PresetCompatibility(
                str(compatibility["minimum_blackforge"]),
                str(compatibility["platform"]),
            ),
            review=PresetReview(
                str(review["reviewer"]),
                str(review["reviewed_at"]),
                str(review["source"]),
            ),
            integrity_sha256=actual_digest,
        )
    except CommunityPresetError:
        raise
    except (KeyError, TypeError) as exc:
        raise CommunityPresetError(f"Malformed community preset: {exc}") from exc
    if require_reviewed and not preset.reviewed:
        raise CommunityPresetError(f"Preset {preset.id!r} is not release-reviewed")
    preset.resolved_packages()
    return preset


def read_community_preset(
    path: Path, *, require_reviewed: bool = False
) -> CommunityPreset:
    try:
        if path.stat().st_size > MAX_PRESET_BYTES:
            raise CommunityPresetError(f"Preset exceeds {MAX_PRESET_BYTES} bytes")
        value = json.loads(path.read_text(encoding="utf-8"))
    except CommunityPresetError:
        raise
    except (OSError, json.JSONDecodeError) as exc:
        raise CommunityPresetError(
            f"Unable to read community preset {path}: {exc}"
        ) from exc
    return CommunityPreset.from_dict(value, require_reviewed=require_reviewed)


def bundled_community_presets() -> tuple[CommunityPreset, ...]:
    location = resources.files("blackforge").joinpath("data/community_presets.json")
    try:
        value = json.loads(location.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CommunityPresetError(
            f"Bundled community presets are unreadable: {exc}"
        ) from exc
    if (
        not isinstance(value, dict)
        or value.get("schema_version") != COMMUNITY_SCHEMA_VERSION
        or set(value) != {"schema_version", "generated_at", "presets"}
    ):
        raise CommunityPresetError("Unsupported bundled community preset index")
    raw_presets = value.get("presets")
    if not isinstance(raw_presets, list):
        raise CommunityPresetError("Bundled community preset index has no presets list")
    presets = tuple(
        CommunityPreset.from_dict(item, require_reviewed=True) for item in raw_presets
    )
    ids = [preset.id for preset in presets]
    if len(ids) != len(set(ids)):
        raise CommunityPresetError("Bundled community presets contain duplicate IDs")
    return tuple(sorted(presets, key=lambda item: item.id))


def resolve_community_preset(preset_id: str) -> CommunityPreset:
    if not isinstance(preset_id, str) or not _ID.fullmatch(preset_id):
        raise CommunityPresetError(f"Invalid community preset ID: {preset_id!r}")
    for preset in bundled_community_presets():
        if preset.id == preset_id:
            return preset
    raise CommunityPresetError(f"Unknown reviewed community preset: {preset_id}")


def resolve_community_operand(value: str) -> CommunityPreset:
    try:
        path = Path(value)
        if path.is_file():
            return read_community_preset(path)
    except OSError:
        pass
    return resolve_community_preset(value)


def compare_community_presets(
    left: CommunityPreset, right: CommunityPreset
) -> dict[str, object]:
    left_packages = set(left.packages)
    right_packages = set(right.packages)
    return {
        "left": {"id": left.id, "version": left.version},
        "right": {"id": right.id, "version": right.version},
        "only_left": sorted(left_packages - right_packages),
        "shared": sorted(left_packages & right_packages),
        "only_right": sorted(right_packages - left_packages),
    }

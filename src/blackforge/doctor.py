"""Strictly user-local diagnostics and repair actions."""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from .completion import script as completion_script
from .storage import atomic_write_text


class DoctorRepairError(RuntimeError):
    """Raised for an invalid repair request."""


@dataclass(frozen=True, slots=True)
class RepairAction:
    kind: str
    path: Path
    reason: str
    root: Path
    status: str = "planned"
    detail: str = ""
    content: str | None = None

    def to_dict(self) -> dict[str, str]:
        return {
            "kind": self.kind,
            "path": str(self.path),
            "reason": self.reason,
            "status": self.status,
            "detail": self.detail,
        }


def _xdg_roots(env: Mapping[str, str]) -> dict[str, Path]:
    home = Path.home()
    defaults = {
        "XDG_CONFIG_HOME": home / ".config",
        "XDG_CACHE_HOME": home / ".cache",
        "XDG_STATE_HOME": home / ".local" / "state",
        "XDG_DATA_HOME": home / ".local" / "share",
    }
    return {
        name: Path(env.get(name) or default).expanduser().resolve()
        for name, default in defaults.items()
    }


def doctor_repair_plan(
    env: Mapping[str, str] | None = None,
    *,
    install_completions: bool = False,
) -> list[RepairAction]:
    roots = _xdg_roots(os.environ if env is None else env)
    actions: list[RepairAction] = []
    for root in roots.values():
        target = root / "blackforge"
        if not target.is_dir():
            actions.append(
                RepairAction(
                    "create-directory",
                    target,
                    "missing user-owned BlackForge directory",
                    root,
                )
            )

    cache_root = roots["XDG_CACHE_HOME"]
    cache = cache_root / "blackforge"
    if cache.is_dir() and not cache.is_symlink():
        for path in sorted(cache.glob("*.json")):
            if not path.is_file() or path.is_symlink():
                continue
            try:
                json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError):
                continue
            except json.JSONDecodeError:
                actions.append(
                    RepairAction(
                        "remove-invalid-cache",
                        path,
                        "cache file is not valid JSON",
                        cache_root,
                    )
                )

    if install_completions:
        data_root = roots["XDG_DATA_HOME"]
        for shell, relative in (
            ("bash", Path("bash-completion/completions/blackforge")),
            ("zsh", Path("zsh/site-functions/_blackforge")),
            ("fish", Path("fish/vendor_completions.d/blackforge.fish")),
        ):
            actions.append(
                RepairAction(
                    "install-completion",
                    data_root / relative,
                    f"install the current {shell} completion",
                    data_root,
                    content=completion_script(shell),
                )
            )
    return actions


def _inside(path: Path, root: Path) -> bool:
    resolved_path = path.resolve()
    resolved_root = root.resolve()
    return resolved_path == resolved_root or resolved_root in resolved_path.parents


def _contains_symlink(path: Path, root: Path) -> bool:
    current = path
    resolved_root = root.resolve()
    while current != current.parent:
        if current.exists() and current.is_symlink():
            return True
        if current.resolve() == resolved_root:
            return False
        current = current.parent
    return False


def _apply_action(action: RepairAction) -> RepairAction:
    if not _inside(action.path, action.root):
        raise DoctorRepairError("repair target is outside its approved XDG root")
    if _contains_symlink(action.path, action.root):
        raise DoctorRepairError("repair target contains a symbolic link")
    if action.kind == "create-directory":
        action.path.mkdir(parents=True, exist_ok=True)
    elif action.kind == "remove-invalid-cache":
        try:
            json.loads(action.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            action.path.unlink()
        else:
            return replace(
                action,
                status="skipped",
                detail="cache became valid before repair",
            )
    elif action.kind == "install-completion":
        if action.content is None:
            raise DoctorRepairError("completion action has no content")
        atomic_write_text(action.path, action.content)
    else:
        raise DoctorRepairError(f"unsupported repair action: {action.kind}")
    return replace(action, status="fixed")


def apply_doctor_repairs(
    actions: Iterable[RepairAction], *, dry_run: bool = False
) -> list[RepairAction]:
    results: list[RepairAction] = []
    for action in actions:
        if dry_run:
            results.append(replace(action, status="planned"))
            continue
        try:
            results.append(_apply_action(action))
        except (DoctorRepairError, OSError, UnicodeError) as exc:
            results.append(replace(action, status="failed", detail=str(exc)))
    return results

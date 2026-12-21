"""Linux host capabilities. A command in PATH alone never proves distro support."""

from __future__ import annotations

import platform
import re
import shutil

from .fedora_inventory import DNF

ARCH_IDS = {"arch", "blackarch"}
MANAGERS = {
    "arch": "pacman",
    "blackarch": "pacman",
    "manjaro": "pacman",
    "endeavouros": "pacman",
    "debian": "apt",
    "ubuntu": "apt",
    "linuxmint": "apt",
    "fedora": "dnf",
    "opensuse": "zypper",
    "opensuse-leap": "zypper",
    "opensuse-tumbleweed": "zypper",
    "alpine": "apk",
    "void": "xbps-install",
    "nixos": "nix",
}


def host_id() -> str:
    if platform.system() != "Linux":
        return platform.system().lower()
    try:
        value = platform.freedesktop_os_release().get("ID", "").lower()
    except (OSError, UnicodeError):
        return "unknown"
    return value if re.fullmatch(r"[a-z0-9._-]{1,64}", value) else "unknown"


def native_supported() -> bool:
    return (
        platform.system() == "Linux"
        and host_id() in ARCH_IDS
        and bool(shutil.which("pacman"))
    )


def system_info() -> dict[str, object]:
    distro = host_id()
    manager = MANAGERS.get(distro)
    return {
        "os": platform.system(),
        "distribution": distro,
        "architecture": platform.machine(),
        "manager": manager or "unknown",
        "manager_found": bool(manager and shutil.which(manager)),
        "mode": "native" if native_supported() else "catalog-only",
        "apt_inventory": distro in {"debian", "ubuntu"}
        and bool(shutil.which("apt-cache")),
        "dnf_inventory": distro == "fedora" and bool(shutil.which(DNF)),
        "next": "blackforge compatibility",
    }

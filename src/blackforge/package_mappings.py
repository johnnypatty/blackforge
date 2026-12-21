"""Reviewed project identities, independent of local package availability."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Mapping:
    package: str
    official_url: str
    split_note: str | None = None
    review_date: str = "2026-12-21"


_GUI = "Wireshark Qt GUI; CLI tools are packaged separately."
_TSHARK = "TShark CLI only; not the entire Arch CLI suite or GUI."


def _apt(index: str) -> dict[str, Mapping]:
    return {
        "arch:core/audit": Mapping("auditd", index + "auditd"),
        "arch:extra/apparmor": Mapping("apparmor", index + "apparmor"),
        "arch:extra/clamav": Mapping("clamav", index + "clamav"),
        "arch:extra/lynis": Mapping("lynis", index + "lynis"),
        "arch:extra/tcpdump": Mapping("tcpdump", index + "tcpdump"),
        "arch:extra/wireshark-cli": Mapping("tshark", index + "tshark", _TSHARK),
        "arch:extra/wireshark-qt": Mapping("wireshark", index + "wireshark", _GUI),
    }


_DEBIAN = "https://packages.debian.org/trixie/"
_FEDORA = "https://packages.fedoraproject.org/pkgs/"
_TARGETS = {
    "ubuntu": _apt("https://packages.ubuntu.com/noble/"),
    "debian": {
        **_apt(_DEBIAN),
        "arch:extra/gitleaks": Mapping("gitleaks", _DEBIAN + "gitleaks"),
    },
    "fedora": {
        "arch:core/audit": Mapping("audit", _FEDORA + "audit/audit/"),
        "arch:extra/clamav": Mapping("clamav", _FEDORA + "clamav/clamav/"),
        "arch:extra/gitleaks": Mapping("gitleaks", _FEDORA + "gitleaks/gitleaks/"),
        "arch:extra/lynis": Mapping("lynis", _FEDORA + "lynis/lynis/"),
        "arch:extra/tcpdump": Mapping("tcpdump", _FEDORA + "tcpdump/tcpdump/"),
        "arch:extra/trivy": Mapping("trivy", _FEDORA + "trivy/trivy/"),
        "arch:extra/wireshark-cli": Mapping(
            "wireshark-cli", _FEDORA + "wireshark/wireshark-cli/", "CLI tools, not GUI."
        ),
        "arch:extra/wireshark-qt": Mapping(
            "wireshark", _FEDORA + "wireshark/wireshark/", _GUI
        ),
    },
}

DEFAULT_REFERENCES = sorted(set().union(*_TARGETS.values()))


def reviewed(distro: str) -> dict[str, Mapping]:
    return _TARGETS.get(distro, {}).copy()

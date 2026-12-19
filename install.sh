#!/usr/bin/env bash
set -euo pipefail

blackforge_release_version='0.7.0'

if [[ "$(uname -s)" != "Linux" ]]; then
    printf 'BlackForge installation requires Linux.\n' >&2
    exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
    printf 'Python 3.10+ is required. On Arch: sudo pacman -S python\n' >&2
    exit 1
fi

python3 -I - <<'PY'
import sys
if sys.version_info < (3, 10):
    raise SystemExit("BlackForge requires Python 3.10 or newer")
PY

project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
umask 022
if [[ $# -eq 1 && "$1" == "--portable" ]]; then
    printf 'Skipping package lock provisioning. Use blackforge --read-only for restricted commands.\n'
elif [[ $# -eq 0 ]]; then
    trap 'printf "Package lock provisioning failed. No app activation occurred.\n" >&2' ERR
    tmpfiles_rule="${project_dir}/packaging/systemd/blackforge.tmpfiles"
    state_lock='/run/lock/blackforge/transaction.lock'
    if [[ ! -f "$tmpfiles_rule" || -L "$tmpfiles_rule" ]]; then
        printf 'The BlackForge package-state lock rule is missing or unsafe.\n' >&2
        printf "No app activation occurred.\\n" >&2
        exit 1
    fi
    if [[ -L "$state_lock" ]]; then
        printf 'Refusing a symbolic-link package-state lock: %s\n' "$state_lock" >&2
        printf "No app activation occurred.\\n" >&2
        exit 1
    fi
    if [[ ! -f "$state_lock" ]]; then
        printf 'Provisioning the shared package-state safety lock...\n'
        if [[ "${EUID}" -eq 0 ]]; then
            install -Dm644 -- "$tmpfiles_rule" /usr/lib/tmpfiles.d/blackforge.conf
            systemd-tmpfiles --create /usr/lib/tmpfiles.d/blackforge.conf
        elif command -v sudo >/dev/null 2>&1; then
            sudo install -Dm644 -- "$tmpfiles_rule" /usr/lib/tmpfiles.d/blackforge.conf
            sudo systemd-tmpfiles --create /usr/lib/tmpfiles.d/blackforge.conf
        else
            printf 'sudo is required once to provision %s.\n' "$state_lock" >&2
            printf "No app activation occurred.\\n" >&2
        exit 1
        fi
    fi
    if [[ ! -f "$state_lock" || -L "$state_lock" ]]; then
        printf 'The shared package-state lock was not safely provisioned: %s\n' \
            "$state_lock" >&2
        printf "No app activation occurred.\\n" >&2
        exit 1
    fi
    trap - ERR
else
    printf 'Usage: bash install.sh [--portable]\n' >&2
    exit 2
fi

python3 -I -B - "$project_dir" <<'PY'
import sys
from pathlib import Path
source = Path(sys.argv[1])
sys.path.insert(0, str(source / "src"))
from blackforge.app_install import main
raise SystemExit(main(["install", str(source)]))
PY

bin_dir="${HOME}/.local/bin"
launcher="${bin_dir}/blackforge"
printf '\nBlackForge %s installed: %s\n' "$blackforge_release_version" "$launcher"
case ":${PATH}:" in
    *":${bin_dir}:"*) ;;
    *)
        printf 'Add this to your shell profile, then open a new terminal:\n'
        printf "  export PATH=\"\$HOME/.local/bin:\$PATH\"\\n"
        ;;
esac
if [[ $# -eq 1 ]]; then
    printf 'Try: blackforge search nmap\n'
    exit 0
fi
printf '\nNext:\n'
printf '  blackforge setup\n'
printf '  blackforge search "subdomain enumeration"\n'
printf '  blackforge install amass\n'
printf '  man blackforge\n'

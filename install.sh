#!/usr/bin/env bash
set -euo pipefail

blackforge_release_version='0.6.0'

if [[ "$(uname -s)" != "Linux" ]]; then
    printf 'BlackForge installation requires Linux.\n' >&2
    exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
    printf 'Python 3.10+ is required. On Arch: sudo pacman -S python\n' >&2
    exit 1
fi

python3 - <<'PY'
import sys
if sys.version_info < (3, 10):
    raise SystemExit("BlackForge requires Python 3.10 or newer")
PY

project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
tmpfiles_rule="${project_dir}/packaging/systemd/blackforge.tmpfiles"
state_lock='/run/lock/blackforge/transaction.lock'
if [[ ! -f "$tmpfiles_rule" || -L "$tmpfiles_rule" ]]; then
    printf 'The BlackForge package-state lock rule is missing or unsafe.\n' >&2
    exit 1
fi
if [[ -L "$state_lock" ]]; then
    printf 'Refusing a symbolic-link package-state lock: %s\n' "$state_lock" >&2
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
        exit 1
    fi
fi
if [[ ! -f "$state_lock" || -L "$state_lock" ]]; then
    printf 'The shared package-state lock was not safely provisioned: %s\n' \
        "$state_lock" >&2
    exit 1
fi
data_home="${XDG_DATA_HOME:-${HOME}/.local/share}"
config_home="${XDG_CONFIG_HOME:-${HOME}/.config}"
if [[ "$HOME" != /* || "$data_home" != /* || "$config_home" != /* ]]; then
    printf 'HOME and XDG data/config paths must be absolute.\n' >&2
    exit 1
fi
raw_install_root="${data_home}/blackforge"
if [[ -L "$raw_install_root" ]]; then
    printf 'Refusing a symbolic-link installation directory: %s\n' \
        "$raw_install_root" >&2
    exit 1
fi
install_root="$(readlink -m -- "$raw_install_root")"
if [[ "$install_root" == "/blackforge" ]]; then
    printf 'Refusing unsafe install path: %s\n' "$install_root" >&2
    exit 1
fi
data_home="$(readlink -m -- "$data_home")"
config_home="$(readlink -m -- "$config_home")"
home_dir="$(readlink -m -- "$HOME")"
venv="${install_root}/venv"
bin_dir="${home_dir}/.local/bin"
launcher="${bin_dir}/blackforge"
marker="${install_root}/.blackforge-install"
marker_value='blackforge-user-install-v1'

if [[ -L "$launcher" ]]; then
    existing_target="$(readlink -- "$launcher")"
    if [[ "$existing_target" != "${venv}/bin/blackforge" ]]; then
        printf 'Refusing to replace an unrelated symlink: %s\n' "$launcher" >&2
        exit 1
    fi
elif [[ -e "$launcher" ]]; then
    printf 'Refusing to replace an existing file: %s\n' "$launcher" >&2
    exit 1
fi

if [[ -e "$install_root" ]]; then
    marker_ok=false
    legacy_ok=false
    if [[ -f "$marker" && "$(cat -- "$marker")" == "$marker_value" ]]; then
        marker_ok=true
    fi
    if [[ -L "$launcher" && -f "${venv}/pyvenv.cfg" ]]; then
        legacy_ok=true
    fi
    if [[ "$marker_ok" != true && "$legacy_ok" != true ]]; then
        printf 'Refusing to modify an installation directory not owned by BlackForge: %s\n' \
            "$install_root" >&2
        exit 1
    fi
fi

mkdir -p -- "$install_root" "$bin_dir"
printf '%s\n' "$marker_value" > "$marker"
python3 -m venv "$venv"
"${venv}/bin/python" -m pip install --disable-pip-version-check --upgrade --no-deps "$project_dir"

ln -sfn -- "${venv}/bin/blackforge" "$launcher"

bash_completion="${data_home}/bash-completion/completions"
zsh_completion="${data_home}/zsh/site-functions"
fish_completion="${config_home}/fish/completions"
man_dir="${data_home}/man/man1"
mkdir -p -- "$bash_completion" "$zsh_completion" "$fish_completion" "$man_dir"
"${venv}/bin/blackforge" completion bash > "${bash_completion}/blackforge"
"${venv}/bin/blackforge" completion zsh > "${zsh_completion}/_blackforge"
"${venv}/bin/blackforge" completion fish > "${fish_completion}/blackforge.fish"
install -m 0644 -- "${project_dir}/docs/blackforge.1" "${man_dir}/blackforge.1"

printf '\nBlackForge %s installed: %s\n' "$blackforge_release_version" "$launcher"
case ":${PATH}:" in
    *":${bin_dir}:"*) ;;
    *)
        printf 'Add this to your shell profile, then open a new terminal:\n'
        printf '  export PATH="$HOME/.local/bin:$PATH"\n'
        ;;
esac
printf '\nNext:\n'
printf '  blackforge setup\n'
printf '  blackforge search "subdomain enumeration"\n'
printf '  blackforge install amass\n'
printf '  man blackforge\n'

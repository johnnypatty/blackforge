from __future__ import annotations

from .commands import LEGACY_ROUTES, PRIMARY_COMMAND_SPECS

PRIMARY_COMMANDS = tuple(spec.name for spec in PRIMARY_COMMAND_SPECS)
LEGACY_COMMANDS = tuple(route.alias for route in LEGACY_ROUTES)
COMMANDS = " ".join((*PRIMARY_COMMANDS, *LEGACY_COMMANDS))
_PRIMARY_HELP = {spec.name: spec.help for spec in PRIMARY_COMMAND_SPECS}
_LEGACY_HELP = {
    route.alias: f"legacy alias for {' '.join(route.destination)}"
    for route in LEGACY_ROUTES
}


def _zsh_command_entries() -> str:
    return " ".join(
        f"'{name}:{_PRIMARY_HELP[name]}'" for name in PRIMARY_COMMANDS
    ) + " " + " ".join(
        f"'{name}:{_LEGACY_HELP[name]}'" for name in LEGACY_COMMANDS
    )


def _fish_command_lines() -> str:
    entries = [
        f"complete -c blackforge -n '__fish_use_subcommand' -a '{name}' -d '{_PRIMARY_HELP[name]}'"
        for name in PRIMARY_COMMANDS
    ]
    entries.extend(
        f"complete -c blackforge -n '__fish_use_subcommand' -a '{name}' -d '{_LEGACY_HELP[name]}'"
        for name in LEGACY_COMMANDS
    )
    return "\n".join(entries)


def script(shell: str) -> str:
    if shell == "bash":
        return f"""# bash completion for BlackForge
# Primary commands come first; legacy aliases remain completable.
# legacy aliases: {' '.join(LEGACY_COMMANDS)}
_blackforge_complete() {{
    local current command
    current="${{COMP_WORDS[COMP_CWORD]}}"
    command="${{COMP_WORDS[1]}}"

    if (( COMP_CWORD == 1 )); then
        mapfile -t COMPREPLY < <(compgen -W "{COMMANDS}" -- "$current")
        return
    fi

    case "$command" in
        install|get|add|remove|rm|uninstall|show|info|status|check|upgrade)
            mapfile -t COMPREPLY < <(
                compgen -W "$(blackforge names --prefix "$current")" -- "$current"
            )
            ;;
    esac
}}
complete -F _blackforge_complete blackforge
"""
    if shell == "zsh":
        return f"""#compdef blackforge
_blackforge() {{
    local -a commands packages
    commands=({_zsh_command_entries()})
    if (( CURRENT == 2 )); then
        _describe 'command' commands
        return
    fi
    case "$words[2]" in
        install|get|add|remove|rm|uninstall|show|info|status|check|upgrade)
            packages=("${{(@f)$(blackforge names --prefix "$PREFIX")}}")
            _describe 'BlackArch package' packages
            ;;
    esac
}}
compdef _blackforge blackforge
"""
    if shell == "fish":
        return f"""# fish completion for BlackForge
complete -c blackforge -f
{_fish_command_lines()}
complete -c blackforge -n '__fish_seen_subcommand_from install get add remove rm uninstall show info status check upgrade' -a '(blackforge names --prefix (commandline -ct))'
"""
    raise ValueError(f"Unsupported shell: {shell}")

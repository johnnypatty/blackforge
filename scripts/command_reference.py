"""Generate a stable Markdown overview from the actual CLI parser."""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs/command-reference.md"


def render():
    sys.path.insert(0, str(ROOT / "src"))
    from blackforge.commands import build_parser
    from blackforge.commands.help import _all_help_parsers, _subparser_action

    parser = build_parser()
    topics = [("", parser), *_all_help_parsers(parser)]
    lines = [
        "# BlackForge command reference",
        "",
        "Use `blackforge help COMMAND` for argument values, defaults and examples.",
        "",
    ]
    descriptions = {}
    for path, child in topics:
        group = _subparser_action(child)
        if group:
            for entry in group._choices_actions:
                descriptions[(path + " " + entry.dest).strip()] = entry.help
        lines += [
            "## " + (path or "Global options"),
            "",
            descriptions.get(path, "") or "",
            "",
        ]
        for action in child._actions:
            if action is group or action.help == argparse.SUPPRESS:
                continue
            names = ", ".join(action.option_strings) or action.dest
            description = (action.help or "Positional argument").replace("\n", " ")
            lines.append(f"- `{names}` — {description}")
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--check", action="store_true")
    if args.parse_args().check:
        if OUTPUT.read_text(encoding="utf-8") != render():
            raise SystemExit(
                "Run python scripts/command_reference.py to refresh the reference"
            )
    else:
        OUTPUT.write_text(render(), encoding="utf-8", newline="\n")

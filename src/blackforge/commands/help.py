from __future__ import annotations

import argparse
from collections.abc import Sequence

from .. import __version__
from ..catalog import CatalogError
from .context import CommandContext, CommandSpec


def _subparser_action(parser: argparse.ArgumentParser):
    return next(
        (
            action
            for action in parser._actions
            if isinstance(action, argparse._SubParsersAction)
        ),
        None,
    )


def _resolve_help_parser(
    parser: argparse.ArgumentParser,
    path: Sequence[str],
) -> argparse.ArgumentParser:
    current = parser
    for component in path:
        action = _subparser_action(current)
        if action is None or component not in action.choices:
            raise CatalogError(f"Unknown help topic: {' '.join(path)}")
        current = action.choices[component]
    return current


def _all_help_parsers(
    parser: argparse.ArgumentParser,
) -> list[tuple[str, argparse.ArgumentParser]]:
    result: list[tuple[str, argparse.ArgumentParser]] = []
    seen: set[int] = set()

    def visit(current: argparse.ArgumentParser, prefix: str) -> None:
        action = _subparser_action(current)
        if action is None:
            return
        for name, child in action.choices.items():
            identity = id(child)
            if identity in seen:
                continue
            seen.add(identity)
            path = f"{prefix} {name}".strip()
            result.append((path, child))
            visit(child, path)

    visit(parser, "")
    return result


def _print_command_help(
    parser: argparse.ArgumentParser,
    path: Sequence[str],
    *,
    show_all: bool = False,
) -> int:
    if show_all:
        parser.print_help()
        for topic, command_parser in _all_help_parsers(parser):
            print(f"\n{'=' * 78}\nblackforge {topic}\n{'=' * 78}")
            command_parser.print_help()
        return 0
    _resolve_help_parser(parser, path).print_help()
    return 0


def _print_turkish_help(path: Sequence[str]) -> int:
    topic = " ".join(path) if path else "baslangic"
    guides = {
        "baslangic": (
            "BlackForge hizli Turkce yardim\n"
            "  blackforge search nmap       Arac ara\n"
            "  blackforge --dry-run install amass  Kurulumu onizle\n"
            "  blackforge community list   Topluluk paketlerini listele\n"
            "  blackforge audit            Guvenlik ve guncellik denetimi\n"
            "  blackforge help --all       Butun Ingilizce komut ayrintilari\n"
        ),
        "install": (
            "Kurulum: blackforge install [--snapshot] [--setup-repo] PAKET...\n"
            "Once guvenli onizleme: blackforge --dry-run install PAKET\n"
            "Onay istemeden devam etmek icin: -y (yalnizca plani inceledikten sonra).\n"
        ),
        "community": (
            "Topluluk koleksiyonlari yalnizca incelenmis paket adlari icerir.\n"
            "  blackforge community list\n"
            "  blackforge community show KIMLIK\n"
            "  blackforge community apply KIMLIK          Önizleme\n"
            "  blackforge community apply KIMLIK --apply  Kurulum\n"
        ),
        "audit": (
            "Denetim: blackforge audit [--output rapor.json]\n"
            "Eski, guvenlik acigi bulunan, depoda olmayan paketleri ve anahtarligi ayirir.\n"
        ),
    }
    if topic not in guides:
        raise CatalogError(
            f"Turkce hizli yardim konusu yok: {topic}. Ayrinti icin `blackforge help {topic}` kullanin."
        )
    print(guides[topic])
    return 0


def configure(parser: argparse.ArgumentParser) -> None:
    parser.description = (
        "Show command-specific usage, options, safety notes, and examples.\n\n"
        "Examples:\n"
        "  blackforge help install\n"
        "  blackforge help profile create\n"
        "  blackforge help --all"
    )
    parser.formatter_class = argparse.RawDescriptionHelpFormatter
    parser.add_argument("path", nargs="*", metavar="COMMAND")
    parser.add_argument(
        "--all",
        action="store_true",
        help="print help for every canonical command and subcommand",
    )
    parser.add_argument(
        "--lang",
        choices=("en", "tr"),
        default="en",
        help="help language for the quick guide (English or Turkish)",
    )


def handle(args: argparse.Namespace, context: CommandContext) -> int:
    if args.lang == "tr":
        return _print_turkish_help(args.path)
    return _print_command_help(context.parser, args.path, show_all=args.all)


SPEC = CommandSpec(
    "help", "show clear help for BlackForge or a specific command", configure, handle
)


def configure_version(parser: argparse.ArgumentParser) -> None:
    pass


def handle_version(args: argparse.Namespace, context: CommandContext) -> int:
    print(f"blackforge {__version__}")
    return 0


VERSION_SPEC = CommandSpec(
    "version",
    "print the installed BlackForge version",
    configure_version,
    handle_version,
)

"""Per-invocation dependencies. Pure commands never construct a package backend."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property

from ..backend import PacmanBackend
from ..catalog import Catalog, load_catalog
from ..history import HistoryStore
from ..sources import InstallReferenceResolver, bundled_arch_catalog
from ..transactions import TransactionJournal


@dataclass(frozen=True)
class CommandContext:
    args: argparse.Namespace
    parser: argparse.ArgumentParser
    backend_factory: Callable[..., PacmanBackend] = PacmanBackend

    @cached_property
    def backend(self) -> PacmanBackend:
        return self.backend_factory(dry_run=self.args.dry_run, assume_yes=self.args.yes)

    @cached_property
    def catalog(self) -> Catalog:
        return load_catalog(self.args.catalog)

    @cached_property
    def package_backend(self) -> PacmanBackend:
        configure = getattr(self.backend, "configure_reference_resolver", None)
        if configure is not None:
            configure(
                InstallReferenceResolver(
                    blackarch=self.catalog, arch=bundled_arch_catalog()
                )
            )
        return self.backend

    @cached_property
    def history(self) -> HistoryStore:
        return HistoryStore()

    @cached_property
    def journal(self) -> TransactionJournal:
        return TransactionJournal()


@dataclass(frozen=True, slots=True)
class CommandSpec:
    name: str
    help: str
    configure: Callable[[argparse.ArgumentParser], None]
    handler: Callable[[argparse.Namespace, CommandContext], int]
    aliases: tuple[str, ...] = ()
    mutation_cases: tuple[tuple[str, ...], ...] = ()

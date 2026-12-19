"""Compatibility names and destinations derived from real command specs."""

from __future__ import annotations

from dataclasses import dataclass

from .context import CommandSpec


@dataclass(frozen=True, slots=True)
class LegacyRoute:
    alias: str
    destination: tuple[str, ...]
    spec: CommandSpec

    @property
    def configure(self):
        return self.spec.configure

    @property
    def handler(self):
        return self.spec.handler

    @property
    def mutation_cases(self):
        return tuple((self.alias, *args[1:]) for args in self.spec.mutation_cases)

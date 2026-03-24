"""Lazy-loading CLI package — each subcommand group lives in its own module."""

from __future__ import annotations

import importlib

import click


class LazyGroup(click.Group):
    """A click Group that defers subcommand imports until invocation."""

    def __init__(
            self,
            *args: object,
            lazy_subcommands: dict[str, str] | None = None,
            **kwargs: object,
    ) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self._lazy_subcommands: dict[str, str] = lazy_subcommands or {}

    def list_commands(self, ctx: click.Context) -> list[str]:
        base = super().list_commands(ctx)
        lazy = sorted(self._lazy_subcommands.keys())
        return base + [name for name in lazy if name not in base]

    def get_command(self, ctx: click.Context, cmd_name: str) -> click.BaseCommand | None:
        if cmd_name in self._lazy_subcommands:
            return self._load_lazy(cmd_name)
        return super().get_command(ctx, cmd_name)

    def _load_lazy(self, cmd_name: str) -> click.BaseCommand:
        ref = self._lazy_subcommands[cmd_name]
        module_path, attr_name = ref.rsplit(":", 1)
        mod = importlib.import_module(module_path)
        return getattr(mod, attr_name)  # type: ignore[no-any-return]

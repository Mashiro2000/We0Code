"""Lazy-loading CLI package — each subcommand group lives in its own module."""

from __future__ import annotations

import importlib
from collections.abc import Callable, MutableMapping, Sequence
from typing import Any

import click


class LazyGroup(click.Group):
    """A click Group that defers subcommand imports until invocation."""

    def __init__(
            self,
            name: str | None = None,
            commands: MutableMapping[str, click.Command] | Sequence[click.Command] | None = None,
            invoke_without_command: bool = False,
            no_args_is_help: bool | None = None,
            subcommand_metavar: str | None = None,
            chain: bool = False,
            result_callback: Callable[..., Any] | None = None,
            lazy_subcommands: dict[str, str] | None = None,
            **kwargs: Any,
    ) -> None:
        super().__init__(
            name=name,
            commands=commands,
            invoke_without_command=invoke_without_command,
            no_args_is_help=no_args_is_help,
            subcommand_metavar=subcommand_metavar,
            chain=chain,
            result_callback=result_callback,
            **kwargs,
        )
        self._lazy_subcommands: dict[str, str] = lazy_subcommands or {}

    def list_commands(self, ctx: click.Context) -> list[str]:
        base = super().list_commands(ctx)
        lazy = sorted(self._lazy_subcommands.keys())
        return base + [name for name in lazy if name not in base]

    def get_command(self, ctx: click.Context, cmd_name: str) -> click.Command | None:
        if cmd_name in self._lazy_subcommands:
            return self._load_lazy(cmd_name)
        return super().get_command(ctx, cmd_name)

    def _load_lazy(self, cmd_name: str) -> click.Command:
        ref = self._lazy_subcommands[cmd_name]
        module_path, attr_name = ref.rsplit(":", 1)
        mod = importlib.import_module(module_path)
        command = getattr(mod, attr_name)
        if not isinstance(command, click.Command):
            raise TypeError(f"{ref} did not resolve to a click.Command")
        return command

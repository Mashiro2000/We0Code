"""Argument parsing helpers for Telegram CLI commands."""

from __future__ import annotations

import click


class TelegramCliArgs:
    """Common argument parsing helpers for Telegram CLI commands."""

    @staticmethod
    def require_at_least(ctx: click.Context, count: int, usage: str) -> list[str]:
        args = list(ctx.args)
        if len(args) < count:
            raise click.UsageError(usage)
        return args

    @staticmethod
    def require_exact(ctx: click.Context, count: int, usage: str) -> list[str]:
        args = list(ctx.args)
        if len(args) != count:
            raise click.UsageError(usage)
        return args

    @staticmethod
    def require_between(
            ctx: click.Context,
            minimum: int,
            maximum: int,
            usage: str,
    ) -> list[str]:
        args = list(ctx.args)
        if not minimum <= len(args) <= maximum:
            raise click.UsageError(usage)
        return args

    @staticmethod
    def parse_int(raw: str, *, label: str) -> int:
        try:
            return int(raw)
        except ValueError as exc:
            raise click.ClickException(f"{label} must be an integer") from exc

"""IM channel launcher entrypoints."""

from __future__ import annotations

import click

from we0_agent.cli import LazyGroup

_LAZY_CHANNEL_SUBCOMMANDS: dict[str, str] = {
    "telegram": "we0_agent.cli.channel_telegram:channel_telegram",
}


@click.group(cls=LazyGroup, lazy_subcommands=_LAZY_CHANNEL_SUBCOMMANDS)
def channel() -> None:
    """Run IM channel integrations."""

"""Telegram message-link formatting helpers."""

from __future__ import annotations

import click

from we0_agent.core.we0.im.telegram_message_link import TelegramMessageLinkService


class TelegramMessageLinkFormatter:
    """Format Telegram message links for public and private groups."""

    @staticmethod
    def format_message_link(
            *,
            chat_id: str,
            message_id: str,
            public_username: str | None = None,
    ) -> str:
        try:
            return TelegramMessageLinkService.format_message_link(
                chat_id=chat_id,
                message_id=message_id,
                public_username=public_username,
            )
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc

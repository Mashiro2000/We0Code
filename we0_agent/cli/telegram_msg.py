"""Telegram message-level CLI commands."""

from __future__ import annotations

import click

from we0_agent.cli._runtime import we0_async_command, We0CliRuntime
from we0_agent.cli.telegram_args import TelegramCliArgs
from we0_agent.cli.telegram_link import TelegramMessageLinkFormatter


@click.group()
def msg() -> None:
    """Telegram-native message operations."""


@msg.command(
    "react",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--project-dir", default=".", show_default=True)
def msg_react(
        ctx: click.Context,
        project_dir: str,
) -> None:
    """Add one Telegram emoji reaction to a message."""
    from we0_agent.core.we0.im.telegram_actions import TelegramNativeControl
    from we0_agent.core.we0.im.current_chat_delivery import CurrentChatToolDelivery

    args = TelegramCliArgs.require_at_least(ctx, 3, "usage: we0 msg react <chatId> <messageId> <emoji>")
    chat_id, message_id, emoji = args[:3]

    async def _run() -> str:
        await TelegramNativeControl.react_from_settings(
            chat_id=chat_id,
            message_id=message_id,
            emoji=emoji,
            project_root=project_dir,
            current_chat_delivery=CurrentChatToolDelivery(
                suppress_direct_reply=True,
            ),
        )
        return "ok"

    We0CliRuntime.invoke(_run)


@msg.command(
    "sticker",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--thread-id", default=None, help="Telegram forum topic thread id.")
@click.option("--reply-to-message-id", default=None, help="Optional Telegram reply target.")
@click.option("--project-dir", default=".", show_default=True)
def msg_sticker(
        ctx: click.Context,
        thread_id: str | None,
        reply_to_message_id: str | None,
        project_dir: str,
) -> None:
    """Send one Telegram sticker by file_id."""
    from we0_agent.core.we0.im.telegram_actions import TelegramNativeControl
    from we0_agent.core.we0.im.current_chat_delivery import CurrentChatToolDelivery

    args = TelegramCliArgs.require_at_least(ctx, 2, "usage: we0 msg sticker <chatId> <sticker_file_id>")
    chat_id, sticker_file_id = args[:2]

    async def _run() -> str:
        await TelegramNativeControl.send_sticker_from_settings(
            chat_id=chat_id,
            sticker_file_id=sticker_file_id,
            thread_id=thread_id,
            reply_to_message_id=reply_to_message_id,
            project_root=project_dir,
            current_chat_delivery=CurrentChatToolDelivery(
                suppress_direct_reply=True,
                log_text="[sticker]",
            ),
        )
        return "ok"

    We0CliRuntime.invoke(_run)


@msg.command(
    "edit",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--project-dir", default=".", show_default=True)
def msg_edit(
        ctx: click.Context,
        project_dir: str,
) -> None:
    """Edit one Telegram text message."""
    from we0_agent.core.we0.im.telegram_actions import TelegramNativeControl

    args = TelegramCliArgs.require_at_least(ctx, 3, 'usage: we0 msg edit <chatId> <messageId> "text"')
    chat_id, message_id, text = args[:3]

    async def _run() -> str:
        await TelegramNativeControl.edit_message_text_from_settings(
            chat_id=chat_id,
            message_id=message_id,
            text=text,
            project_root=project_dir,
        )
        return "ok"

    We0CliRuntime.invoke(_run)


@msg.command(
    "delete",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--project-dir", default=".", show_default=True)
def msg_delete(
        ctx: click.Context,
        project_dir: str,
) -> None:
    """Delete one Telegram message."""
    from we0_agent.core.we0.im.telegram_actions import TelegramNativeControl

    args = TelegramCliArgs.require_at_least(ctx, 2, "usage: we0 msg delete <chatId> <messageId>")
    chat_id, message_id = args[:2]

    async def _run() -> str:
        await TelegramNativeControl.delete_message_from_settings(
            chat_id=chat_id,
            message_id=message_id,
            project_root=project_dir,
        )
        return "ok"

    We0CliRuntime.invoke(_run)


@msg.command("sticker-find")
@we0_async_command()
@click.argument("query")
@click.option("--limit", default=10, type=int, show_default=True)
async def msg_sticker_find(query: str, limit: int) -> str:
    """Search cached Telegram stickers by emoji."""
    from we0_agent.core.we0.im.telegram_actions import TelegramNativeControl

    matches = await TelegramNativeControl.find_stickers(query, limit=limit)
    if not matches:
        return "(empty)"
    return "\n".join(
        " ".join([
            f"file_id={item.file_id}",
            f"emoji={item.emoji or '(none)'}",
            f"set_name={item.set_name or '(none)'}",
            f"seen_count={item.seen_count}",
        ])
        for item in matches
    )


@msg.command("link")
@we0_async_command()
@click.argument("chat_id")
@click.argument("message_id")
@click.option("--username", default=None, help="Optional public Telegram group username.")
@click.option("--project-dir", default=".", show_default=True)
async def msg_link(
        chat_id: str,
        message_id: str,
        username: str | None,
        project_dir: str,
) -> str:
    """Generate one Telegram message link."""
    from we0_agent.core.we0.im.telegram_actions import TelegramNativeControl

    public_username = username
    if public_username is None:
        try:
            chat = await TelegramNativeControl.get_chat_from_settings(
                chat_id=chat_id,
                project_root=project_dir,
            )
        except Exception:
            chat = None
        if isinstance(chat, dict):
            public_username = str(chat.get("username") or "").strip() or None

    return TelegramMessageLinkFormatter.format_message_link(
        chat_id=chat_id,
        message_id=message_id,
        public_username=public_username,
    )

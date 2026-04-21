"""Current-chat file delivery CLI commands."""

from __future__ import annotations

import os
from typing import Literal

import click

from we0_agent.cli._runtime import We0CliRuntime
from we0_agent.core.we0.selfie.album_policy import SelfieAlbumAccessError


class SendTargetResolver:
    @staticmethod
    def resolve_chat_id(explicit_chat_id: str | None) -> str:
        normalized = (explicit_chat_id or "").strip()
        if normalized:
            return normalized
        env_value = str(os.environ.get("WE0_CHAT_ID") or "").strip()
        if env_value:
            return env_value
        raise click.ClickException("target chat is required; pass --chat or run inside IM with WE0_CHAT_ID set")

    @staticmethod
    def resolve_thread_id(explicit_thread_id: str | None) -> str | None:
        normalized = (explicit_thread_id or "").strip()
        if normalized:
            return normalized
        env_value = str(os.environ.get("WE0_THREAD_ID") or "").strip()
        return env_value or None


def _send_media_impl(
        *,
        ctx: click.Context,
        kind: Literal["image", "file", "video", "audio", "voice"],
        usage: str,
        explicit_chat_id: str | None,
        explicit_thread_id: str | None,
) -> None:
    from we0_agent.core.we0.im.telegram_actions import TelegramNativeControl
    from we0_agent.core.we0.im.current_chat_delivery import CurrentChatToolDelivery

    args = list(ctx.args)
    if not (1 <= len(args) <= 2):
        raise click.UsageError(usage)

    path = args[0]
    caption = args[1] if len(args) >= 2 else None
    chat_id = SendTargetResolver.resolve_chat_id(explicit_chat_id)
    thread_id = SendTargetResolver.resolve_thread_id(explicit_thread_id)

    async def _run() -> str:
        try:
            await TelegramNativeControl.send_attachment_from_settings(
                chat_id=chat_id,
                path=path,
                kind=kind,
                caption=caption,
                thread_id=thread_id,
                current_chat_delivery=CurrentChatToolDelivery(
                    suppress_direct_reply=True,
                    log_text=caption,
                    voice_sent_by_tool=kind in {"audio", "voice"},
                ),
            )
        except SelfieAlbumAccessError as exc:
            raise click.ClickException(str(exc)) from exc
        return "ok"

    We0CliRuntime.invoke(_run)


@click.group()
def send() -> None:
    """Send files to the current Telegram conversation or an explicit chat."""


@send.command(
    "photo",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--chat", "chat_id", default=None, help="Explicit Telegram chat ID.")
@click.option("--thread", "thread_id", default=None, help="Optional Telegram forum topic thread id.")
def send_photo(ctx: click.Context, chat_id: str | None, thread_id: str | None) -> None:
    _send_media_impl(
        ctx=ctx,
        kind="image",
        usage='usage: we0 send photo [--chat <chatId>] [--thread <threadId>] <path> ["caption"]',
        explicit_chat_id=chat_id,
        explicit_thread_id=thread_id,
    )


@send.command(
    "image",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--chat", "chat_id", default=None, help="Explicit Telegram chat ID.")
@click.option("--thread", "thread_id", default=None, help="Optional Telegram forum topic thread id.")
def send_image(ctx: click.Context, chat_id: str | None, thread_id: str | None) -> None:
    _send_media_impl(
        ctx=ctx,
        kind="image",
        usage='usage: we0 send image [--chat <chatId>] [--thread <threadId>] <path> ["caption"]',
        explicit_chat_id=chat_id,
        explicit_thread_id=thread_id,
    )


@send.command(
    "file",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--chat", "chat_id", default=None, help="Explicit Telegram chat ID.")
@click.option("--thread", "thread_id", default=None, help="Optional Telegram forum topic thread id.")
def send_file(ctx: click.Context, chat_id: str | None, thread_id: str | None) -> None:
    _send_media_impl(
        ctx=ctx,
        kind="file",
        usage='usage: we0 send file [--chat <chatId>] [--thread <threadId>] <path> ["caption"]',
        explicit_chat_id=chat_id,
        explicit_thread_id=thread_id,
    )


@send.command(
    "document",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--chat", "chat_id", default=None, help="Explicit Telegram chat ID.")
@click.option("--thread", "thread_id", default=None, help="Optional Telegram forum topic thread id.")
def send_document(ctx: click.Context, chat_id: str | None, thread_id: str | None) -> None:
    _send_media_impl(
        ctx=ctx,
        kind="file",
        usage='usage: we0 send document [--chat <chatId>] [--thread <threadId>] <path> ["caption"]',
        explicit_chat_id=chat_id,
        explicit_thread_id=thread_id,
    )


@send.command(
    "audio",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--chat", "chat_id", default=None, help="Explicit Telegram chat ID.")
@click.option("--thread", "thread_id", default=None, help="Optional Telegram forum topic thread id.")
def send_audio(ctx: click.Context, chat_id: str | None, thread_id: str | None) -> None:
    _send_media_impl(
        ctx=ctx,
        kind="audio",
        usage='usage: we0 send audio [--chat <chatId>] [--thread <threadId>] <path> ["caption"]',
        explicit_chat_id=chat_id,
        explicit_thread_id=thread_id,
    )


@send.command(
    "video",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--chat", "chat_id", default=None, help="Explicit Telegram chat ID.")
@click.option("--thread", "thread_id", default=None, help="Optional Telegram forum topic thread id.")
def send_video(ctx: click.Context, chat_id: str | None, thread_id: str | None) -> None:
    _send_media_impl(
        ctx=ctx,
        kind="video",
        usage='usage: we0 send video [--chat <chatId>] [--thread <threadId>] <path> ["caption"]',
        explicit_chat_id=chat_id,
        explicit_thread_id=thread_id,
    )


@send.command(
    "voice",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--chat", "chat_id", default=None, help="Explicit Telegram chat ID.")
@click.option("--thread", "thread_id", default=None, help="Optional Telegram forum topic thread id.")
def send_voice(ctx: click.Context, chat_id: str | None, thread_id: str | None) -> None:
    _send_media_impl(
        ctx=ctx,
        kind="voice",
        usage='usage: we0 send voice [--chat <chatId>] [--thread <threadId>] <path> ["caption"]',
        explicit_chat_id=chat_id,
        explicit_thread_id=thread_id,
    )

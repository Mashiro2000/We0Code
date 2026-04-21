"""Telegram direct-message CLI commands."""

from __future__ import annotations

from typing import Literal

import click

from we0_agent.cli._runtime import We0CliRuntime
from we0_agent.cli.telegram_args import TelegramCliArgs
from we0_agent.core.we0.selfie.album_policy import SelfieAlbumAccessError


@click.command(
    "dm",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--project-dir", default=".", show_default=True)
def dm_send(
        ctx: click.Context,
        project_dir: str,
) -> None:
    """Send one Telegram direct message."""
    from we0_agent.core.we0.im.telegram_actions import TelegramNativeControl
    from we0_agent.core.we0.im.current_chat_delivery import CurrentChatToolDelivery

    args = TelegramCliArgs.require_at_least(ctx, 2, 'usage: we0 dm <userId> "message"')
    user_id, text = args[:2]

    async def _run() -> str:
        await TelegramNativeControl.send_message_from_settings(
            chat_id=user_id,
            text=text,
            project_root=project_dir,
            current_chat_delivery=CurrentChatToolDelivery(
                suppress_direct_reply=True,
                log_text=text,
            ),
        )
        return "ok"

    We0CliRuntime.invoke(_run)


def _dm_send_media_impl(
        *,
        ctx: click.Context,
        kind: Literal["image", "file", "video", "audio", "voice"],
        usage: str,
        project_dir: str,
) -> None:
    from we0_agent.core.we0.im.telegram_actions import TelegramNativeControl
    from we0_agent.core.we0.im.current_chat_delivery import CurrentChatToolDelivery

    args = TelegramCliArgs.require_at_least(ctx, 2, usage)
    user_id, path = args[:2]
    caption = args[2] if len(args) >= 3 else None

    async def _run() -> str:
        try:
            await TelegramNativeControl.send_attachment_from_settings(
                chat_id=user_id,
                path=path,
                kind=kind,
                caption=caption,
                project_root=project_dir,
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


@click.command(
    "dm-photo",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--project-dir", default=".", show_default=True)
def dm_send_photo(
        ctx: click.Context,
        project_dir: str,
) -> None:
    """Send one Telegram direct-message photo."""
    _dm_send_media_impl(
        ctx=ctx,
        kind="image",
        usage='usage: we0 dm-photo <userId> <path> ["caption"]',
        project_dir=project_dir,
    )


@click.command(
    "dm-file",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--project-dir", default=".", show_default=True)
def dm_send_file(
        ctx: click.Context,
        project_dir: str,
) -> None:
    """Send one Telegram direct-message file/document."""
    _dm_send_media_impl(
        ctx=ctx,
        kind="file",
        usage='usage: we0 dm-file <userId> <path> ["caption"]',
        project_dir=project_dir,
    )


@click.command(
    "dm-video",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--project-dir", default=".", show_default=True)
def dm_send_video(
        ctx: click.Context,
        project_dir: str,
) -> None:
    """Send one Telegram direct-message video."""
    _dm_send_media_impl(
        ctx=ctx,
        kind="video",
        usage='usage: we0 dm-video <userId> <path> ["caption"]',
        project_dir=project_dir,
    )


@click.command(
    "dm-audio",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--project-dir", default=".", show_default=True)
def dm_send_audio(
        ctx: click.Context,
        project_dir: str,
) -> None:
    """Send one Telegram direct-message audio file."""
    _dm_send_media_impl(
        ctx=ctx,
        kind="audio",
        usage='usage: we0 dm-audio <userId> <path> ["caption"]',
        project_dir=project_dir,
    )


@click.command(
    "dm-voice",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--project-dir", default=".", show_default=True)
def dm_send_voice(
        ctx: click.Context,
        project_dir: str,
) -> None:
    """Send one Telegram direct-message voice message."""
    _dm_send_media_impl(
        ctx=ctx,
        kind="voice",
        usage='usage: we0 dm-voice <userId> <path> ["caption"]',
        project_dir=project_dir,
    )

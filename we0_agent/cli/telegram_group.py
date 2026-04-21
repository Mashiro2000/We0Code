"""Telegram group CLI commands."""

from __future__ import annotations

from typing import Literal

import click

from we0_agent.cli._runtime import we0_async_command, We0CliRuntime
from we0_agent.cli.telegram_args import TelegramCliArgs
from we0_agent.cli.telegram_group_support import TelegramGroupCliFormatter, TelegramGroupCliLoader
from we0_agent.core.we0.im.store import IMBindingStore
from we0_agent.core.we0.selfie.album_policy import SelfieAlbumAccessError
from we0_agent.core.we0.storage.group_log_storage import GroupDirectoryEntry, GroupLogStorage
from we0_agent.core.session.message import AssistantMessage, UserMessage


@click.group()
def group() -> None:
    """Telegram group operations."""


@group.command("list")
@we0_async_command()
@click.option("--project-dir", default=".", show_default=True)
async def group_list(project_dir: str) -> str:
    """List known Telegram groups from file-backed We0 logs."""
    if entries := await GroupLogStorage.list_groups():
        entries = await TelegramGroupCliLoader.enrich_group_entries_with_remote_info(entries, project_dir=project_dir)
        return TelegramGroupCliFormatter.format_group_directory(entries)

    groups = [
        binding
        for binding in await IMBindingStore.list()
        if binding.platform == "telegram" and str(binding.chat_id).startswith("-")
    ]
    if not groups:
        return "(empty)"
    directory_entries = await TelegramGroupCliLoader.enrich_group_entries_with_remote_info([
        GroupDirectoryEntry(
            chat_id=binding.chat_id,
            title=binding.chat_id,
            member_count=None,
        )
        for binding in groups
    ], project_dir=project_dir)
    return TelegramGroupCliFormatter.format_group_directory(directory_entries)


@group.command(
    "send",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--thread-id", default=None, help="Telegram forum topic thread id.")
@click.option("--reply-to-message-id", default=None, help="Optional Telegram reply target.")
@click.option("--project-dir", default=".", show_default=True)
def group_send(
        ctx: click.Context,
        thread_id: str | None,
        reply_to_message_id: str | None,
        project_dir: str,
) -> None:
    """Send one message to a Telegram group."""
    from we0_agent.core.we0.im.telegram_actions import TelegramNativeControl
    from we0_agent.core.we0.im.current_chat_delivery import CurrentChatToolDelivery

    args = TelegramCliArgs.require_at_least(ctx, 2, 'usage: we0 group send <chatId> "message"')
    chat_id, text = args[:2]

    async def _run() -> str:
        await TelegramNativeControl.send_message_from_settings(
            chat_id=chat_id,
            text=text,
            thread_id=thread_id,
            reply_to_message_id=reply_to_message_id,
            project_root=project_dir,
            current_chat_delivery=CurrentChatToolDelivery(
                suppress_direct_reply=True,
                log_text=text,
            ),
        )
        return "ok"

    We0CliRuntime.invoke(_run)


def _group_send_media_impl(
        *,
        ctx: click.Context,
        kind: Literal["image", "file", "video", "audio", "voice"],
        usage: str,
        thread_id: str | None,
        reply_to_message_id: str | None,
        project_dir: str,
) -> None:
    from we0_agent.core.we0.im.telegram_actions import TelegramNativeControl
    from we0_agent.core.we0.im.current_chat_delivery import CurrentChatToolDelivery

    args = TelegramCliArgs.require_at_least(ctx, 2, usage)
    chat_id, path = args[:2]
    caption = args[2] if len(args) >= 3 else None

    async def _run() -> str:
        try:
            await TelegramNativeControl.send_attachment_from_settings(
                chat_id=chat_id,
                path=path,
                kind=kind,
                caption=caption,
                thread_id=thread_id,
                reply_to_message_id=reply_to_message_id,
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


@group.command(
    "send-photo",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--thread-id", default=None, help="Telegram forum topic thread id.")
@click.option("--reply-to-message-id", default=None, help="Optional Telegram reply target.")
@click.option("--project-dir", default=".", show_default=True)
def group_send_photo(
        ctx: click.Context,
        thread_id: str | None,
        reply_to_message_id: str | None,
        project_dir: str,
) -> None:
    """Send one photo to a Telegram group."""
    _group_send_media_impl(
        ctx=ctx,
        kind="image",
        usage='usage: we0 group send-photo <chatId> <path> ["caption"]',
        thread_id=thread_id,
        reply_to_message_id=reply_to_message_id,
        project_dir=project_dir,
    )


@group.command(
    "send-document",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--thread-id", default=None, help="Telegram forum topic thread id.")
@click.option("--reply-to-message-id", default=None, help="Optional Telegram reply target.")
@click.option("--project-dir", default=".", show_default=True)
def group_send_document(
        ctx: click.Context,
        thread_id: str | None,
        reply_to_message_id: str | None,
        project_dir: str,
) -> None:
    """Send one document/file to a Telegram group."""
    _group_send_media_impl(
        ctx=ctx,
        kind="file",
        usage='usage: we0 group send-document <chatId> <path> ["caption"]',
        thread_id=thread_id,
        reply_to_message_id=reply_to_message_id,
        project_dir=project_dir,
    )


@group.command(
    "send-file",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--thread-id", default=None, help="Telegram forum topic thread id.")
@click.option("--reply-to-message-id", default=None, help="Optional Telegram reply target.")
@click.option("--project-dir", default=".", show_default=True)
def group_send_file(
        ctx: click.Context,
        thread_id: str | None,
        reply_to_message_id: str | None,
        project_dir: str,
) -> None:
    """Alias for send-document."""
    _group_send_media_impl(
        ctx=ctx,
        kind="file",
        usage='usage: we0 group send-file <chatId> <path> ["caption"]',
        thread_id=thread_id,
        reply_to_message_id=reply_to_message_id,
        project_dir=project_dir,
    )


@group.command(
    "send-video",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--thread-id", default=None, help="Telegram forum topic thread id.")
@click.option("--reply-to-message-id", default=None, help="Optional Telegram reply target.")
@click.option("--project-dir", default=".", show_default=True)
def group_send_video(
        ctx: click.Context,
        thread_id: str | None,
        reply_to_message_id: str | None,
        project_dir: str,
) -> None:
    """Send one video to a Telegram group."""
    _group_send_media_impl(
        ctx=ctx,
        kind="video",
        usage='usage: we0 group send-video <chatId> <path> ["caption"]',
        thread_id=thread_id,
        reply_to_message_id=reply_to_message_id,
        project_dir=project_dir,
    )


@group.command(
    "send-audio",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--thread-id", default=None, help="Telegram forum topic thread id.")
@click.option("--reply-to-message-id", default=None, help="Optional Telegram reply target.")
@click.option("--project-dir", default=".", show_default=True)
def group_send_audio(
        ctx: click.Context,
        thread_id: str | None,
        reply_to_message_id: str | None,
        project_dir: str,
) -> None:
    """Send one audio file to a Telegram group."""
    _group_send_media_impl(
        ctx=ctx,
        kind="audio",
        usage='usage: we0 group send-audio <chatId> <path> ["caption"]',
        thread_id=thread_id,
        reply_to_message_id=reply_to_message_id,
        project_dir=project_dir,
    )


@group.command(
    "send-voice",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--thread-id", default=None, help="Telegram forum topic thread id.")
@click.option("--reply-to-message-id", default=None, help="Optional Telegram reply target.")
@click.option("--project-dir", default=".", show_default=True)
def group_send_voice(
        ctx: click.Context,
        thread_id: str | None,
        reply_to_message_id: str | None,
        project_dir: str,
) -> None:
    """Send one voice message to a Telegram group."""
    _group_send_media_impl(
        ctx=ctx,
        kind="voice",
        usage='usage: we0 group send-voice <chatId> <path> ["caption"]',
        thread_id=thread_id,
        reply_to_message_id=reply_to_message_id,
        project_dir=project_dir,
    )


@group.command(
    "pin",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--disable-notification", is_flag=True, default=False)
@click.option("--project-dir", default=".", show_default=True)
def group_pin(ctx: click.Context, disable_notification: bool, project_dir: str) -> None:
    """Pin one Telegram group message."""
    from we0_agent.core.we0.im.telegram_actions import TelegramNativeControl

    chat_id, message_id = TelegramCliArgs.require_exact(
        ctx,
        2,
        "usage: we0 group pin <chatId> <messageId>",
    )

    async def _run() -> str:
        await TelegramNativeControl.pin_chat_message_from_settings(
            chat_id=chat_id,
            message_id=message_id,
            disable_notification=disable_notification,
            project_root=project_dir,
        )
        return "ok"

    We0CliRuntime.invoke(_run)


@group.command(
    "unpin",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--project-dir", default=".", show_default=True)
def group_unpin(ctx: click.Context, project_dir: str) -> None:
    """Unpin one Telegram group message."""
    from we0_agent.core.we0.im.telegram_actions import TelegramNativeControl

    args = TelegramCliArgs.require_between(ctx, 1, 2, "usage: we0 group unpin <chatId> [messageId]")
    chat_id = args[0]
    message_id = args[1] if len(args) == 2 else None

    async def _run() -> str:
        await TelegramNativeControl.unpin_chat_message_from_settings(
            chat_id=chat_id,
            message_id=message_id,
            project_root=project_dir,
        )
        return "ok"

    We0CliRuntime.invoke(_run)


@group.command(
    "leave",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--project-dir", default=".", show_default=True)
def group_leave(ctx: click.Context, project_dir: str) -> None:
    """Leave one Telegram group."""
    from we0_agent.core.we0.im.telegram_actions import TelegramNativeControl

    chat_id = TelegramCliArgs.require_exact(ctx, 1, "usage: we0 group leave <chatId>")[0]

    async def _run() -> str:
        await TelegramNativeControl.leave_chat_from_settings(
            chat_id=chat_id,
            project_root=project_dir,
        )
        return "ok"

    We0CliRuntime.invoke(_run)


@group.command(
    "history",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
def group_history(ctx: click.Context) -> None:
    """Show recent messages from one Telegram group."""
    args = TelegramCliArgs.require_at_least(ctx, 1, "usage: we0 group history <chatId> [limit]")
    chat_id = args[0]
    limit = 20
    if len(args) >= 2:
        limit = TelegramCliArgs.parse_int(args[1], label="limit")

    async def _run() -> str:
        if entries := await GroupLogStorage.history(chat_id, limit=limit):
            return TelegramGroupCliFormatter.format_group_log_history(entries)
        _row, messages = await TelegramGroupCliLoader.load_group_transcript(chat_id)
        return TelegramGroupCliFormatter.format_group_history(messages, limit=limit)

    We0CliRuntime.invoke(_run)


@group.command(
    "search",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--limit", default=20, show_default=True, type=int)
@click.option("--chat-id", default=None, help="Restrict search to one Telegram group.")
def group_search(ctx: click.Context, limit: int, chat_id: str | None) -> None:
    """Search Telegram group logs."""
    from we0_agent.core.project.bootstrap import instance_bootstrap
    from we0_agent.core.project.instance import Instance
    from we0_agent.core.session.session import Session

    args = TelegramCliArgs.require_at_least(ctx, 1, "usage: we0 group search [chatId] <keyword>")

    resolved_chat_id = chat_id
    if resolved_chat_id is None and len(args) >= 2 and str(args[0]).startswith("-"):
        resolved_chat_id = args.pop(0)
    keyword = " ".join(args).strip()
    if not keyword:
        raise click.ClickException("keyword cannot be empty")

    async def _run() -> str:
        if matches := await GroupLogStorage.search(keyword, limit=limit, chat_id=resolved_chat_id):
            return TelegramGroupCliFormatter.format_group_search_matches(matches)

        needle = keyword.lower()
        fallback_matches: list[str] = []
        groups = [
            binding
            for binding in await IMBindingStore.list()
            if binding.platform == "telegram"
               and str(binding.chat_id).startswith("-")
               and (resolved_chat_id is None or binding.chat_id == resolved_chat_id)
        ]
        for binding in groups:
            if len(fallback_matches) >= limit:
                break

            async def _session_messages():
                return await Session.stream_messages(binding.session_id)

            messages = await Instance.provide(binding.project_dir, _session_messages, init=instance_bootstrap)
            for message in messages:
                text = TelegramGroupCliFormatter.extract_thread_message_text(message)
                if not text or needle not in text.lower():
                    continue
                if isinstance(message.info, UserMessage):
                    label = TelegramGroupCliFormatter.extract_im_sender_label(message) or "Unknown"
                elif isinstance(message.info, AssistantMessage):
                    label = "We0"
                else:
                    continue
                fallback_matches.append(
                    f"chat_id={binding.chat_id} session_id={binding.session_id} [{label}] {' '.join(text.split())}"
                )
                if len(fallback_matches) >= limit:
                    break

        if not fallback_matches:
            target = f"{resolved_chat_id} " if resolved_chat_id else ""
            return f"No group matches found for: {target}{keyword}".strip()
        return "\n".join(fallback_matches)

    We0CliRuntime.invoke(_run)


@group.command(
    "context",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--limit", default=100, show_default=True, type=int, help="Recent history lines to include.")
@click.option("--project-dir", default=".", show_default=True)
def group_context(ctx: click.Context, limit: int, project_dir: str) -> None:
    """Show full Telegram group context."""
    from we0_agent.core.we0.im.group_context import TelegramGroupContextService

    chat_id = TelegramCliArgs.require_exact(ctx, 1, "usage: we0 group context <chatId>")[0]

    async def _run() -> str:
        return await TelegramGroupContextService.build_text(
            chat_id,
            history_limit=limit,
            project_root=project_dir,
        )

    We0CliRuntime.invoke(_run)


@group.command("patrol")
@we0_async_command()
async def group_patrol() -> str:
    """Show persisted Telegram group patrol state."""
    from we0_agent.core.we0.im.patrol_state import TelegramGroupPatrolStateStorage

    records = await TelegramGroupPatrolStateStorage.list_records()
    if not records:
        return "(empty)"
    lines: list[str] = []
    for record in records[:10]:
        lines.append(We0CliRuntime.format_lines([
            ("chat_id", record.chat_id),
            ("session_id", record.session_id),
            ("skipped_count", record.skipped_count),
            ("recent_messages", len(record.recent_messages)),
            ("last_message_at", record.last_message_at or "(none)"),
            ("last_bot_reply_at", record.last_bot_reply_at or "(none)"),
            ("updated_at", record.updated_at or "(none)"),
        ]))
    return "\n\n".join(lines)


@group.group("rules")
def group_rules() -> None:
    """Manage persisted per-group rules."""


@group_rules.command(
    "show",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
def group_rules_show(ctx: click.Context) -> None:
    """Show persisted rules for one group."""
    from we0_agent.core.we0.storage.group_rules_storage import GroupRulesStorage

    chat_id = TelegramCliArgs.require_exact(ctx, 1, "usage: we0 group rules show <chatId>")[0]

    async def _run() -> str:
        return await GroupRulesStorage.show(chat_id)

    We0CliRuntime.invoke(_run)


@group_rules.command(
    "set",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
def group_rules_set(ctx: click.Context) -> None:
    """Replace all persisted rules for one group."""
    from we0_agent.core.we0.storage.group_rules_storage import GroupRulesStorage

    args = TelegramCliArgs.require_at_least(ctx, 2, 'usage: we0 group rules set <chatId> "rule text"')
    chat_id = args[0]
    content = " ".join(args[1:]).strip()

    async def _run() -> str:
        document = await GroupRulesStorage.set(chat_id, content)
        return "ok" if not document.is_empty else "cleared"

    We0CliRuntime.invoke(_run)


@group_rules.command(
    "add",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
def group_rules_add(ctx: click.Context) -> None:
    """Append one persisted rule for a group."""
    from we0_agent.core.we0.storage.group_rules_storage import GroupRulesStorage

    args = TelegramCliArgs.require_at_least(ctx, 2, 'usage: we0 group rules add <chatId> "rule text"')
    chat_id = args[0]
    content = " ".join(args[1:]).strip()

    async def _run() -> str:
        changed = await GroupRulesStorage.add(chat_id, content)
        return "ok" if changed else "duplicate"

    We0CliRuntime.invoke(_run)


@group_rules.command(
    "clear",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
def group_rules_clear(ctx: click.Context) -> None:
    """Clear all persisted rules for one group."""
    from we0_agent.core.we0.storage.group_rules_storage import GroupRulesStorage

    chat_id = TelegramCliArgs.require_exact(ctx, 1, "usage: we0 group rules clear <chatId>")[0]

    async def _run() -> str:
        cleared = await GroupRulesStorage.clear(chat_id)
        return "ok" if cleared else "missing"

    We0CliRuntime.invoke(_run)

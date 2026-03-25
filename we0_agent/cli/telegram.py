"""Telegram-related CLI commands: im, dm, msg, group, group rules."""

from __future__ import annotations

import asyncio
import re
from datetime import datetime

import click

from we0_agent.cli._runtime import alma_async_command, AlmaCliRuntime

_SENDER_NAME_RE = re.compile(r"^Sender Name:\s*(.+)$", re.MULTILINE)
_SENDER_USERNAME_RE = re.compile(r"^Sender Username:\s*(.+)$", re.MULTILINE)


def _extract_thread_message_text(message: object) -> str:
    from we0_agent.core.session.message import TextPart

    parts = [
        part.text.strip()
        for part in message.parts  # type: ignore[attr-defined]
        if isinstance(part, TextPart)
           and not part.synthetic
           and part.text
           and part.text.strip()
    ]
    return "\n".join(parts).strip()


def _extract_im_sender_label(message: object) -> str | None:
    from we0_agent.core.session.message import TextPart, UserMessage

    if not isinstance(message.info, UserMessage):  # type: ignore[attr-defined]
        return None

    for part in message.parts:  # type: ignore[attr-defined]
        if not isinstance(part, TextPart) or not part.synthetic:
            continue
        text = (part.text or "").strip()
        if not text.startswith("[IM Context]"):
            continue
        if match := _SENDER_NAME_RE.search(text):
            return match.group(1).strip()
        if match := _SENDER_USERNAME_RE.search(text):
            return match.group(1).strip()
    return None


def _format_last_active(timestamp: float) -> str:
    if timestamp <= 0:
        return "(unknown)"
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")


def _format_group_directory(entries: list[object]) -> str:
    if not entries:
        return "(empty)"
    chunks: list[str] = []
    for entry in entries:
        members = ", ".join(entry.known_members[:5]) or "none yet"  # type: ignore[attr-defined]
        chunks.append(AlmaCliRuntime.format_lines([
            ("title", entry.title),  # type: ignore[attr-defined]
            ("chat_id", entry.chat_id),  # type: ignore[attr-defined]
            ("type", entry.chat_type or "(unknown)"),  # type: ignore[attr-defined]
            ("member_count", entry.member_count if entry.member_count is not None else "(unknown)"),
            # type: ignore[attr-defined]
            ("known_members", entry.known_member_count),  # type: ignore[attr-defined]
            ("members_preview", members),
            ("last_active", _format_last_active(entry.last_active_ts)),  # type: ignore[attr-defined]
        ]))
    return "\n\n".join(chunks)


def _format_group_history(messages: list[object], *, limit: int) -> str:
    from we0_agent.core.session.message import AssistantMessage, UserMessage

    visible: list[tuple[str, str]] = []
    for message in messages:
        text = _extract_thread_message_text(message)
        if not text:
            continue
        if isinstance(message.info, UserMessage):  # type: ignore[attr-defined]
            label = _extract_im_sender_label(message) or "Unknown"
        elif isinstance(message.info, AssistantMessage):  # type: ignore[attr-defined]
            label = "Alma"
        else:
            continue
        visible.append((label, " ".join(text.split())))

    tail = visible[-max(limit, 1):]
    if not tail:
        return "(empty)"
    return "\n".join(
        f"[{index}] [{label}] {text}"
        for index, (label, text) in enumerate(tail, start=1)
    )


def _format_group_log_history(entries: list[object]) -> str:
    if not entries:
        return "(empty)"
    return "\n".join(
        f"[{index}] [{entry.sender_name}] {entry.text}"  # type: ignore[attr-defined]
        for index, entry in enumerate(entries, start=1)
    )


def _format_group_search_matches(matches: list[object]) -> str:
    if not matches:
        return ""
    return "\n".join(match.render() for match in matches)  # type: ignore[attr-defined]


async def _enrich_group_entries_with_remote_info(
        entries: list[object],
        *,
        project_dir: str | None = None,
) -> list[object]:
    from we0_agent.core.im.telegram_actions import TelegramNativeControl

    async def _enrich(entry: object) -> object:
        chat_result, count_result = await asyncio.gather(
            TelegramNativeControl.get_chat_from_settings(
                chat_id=entry.chat_id,  # type: ignore[attr-defined]
                project_root=project_dir,
            ),
            TelegramNativeControl.get_chat_member_count_from_settings(
                chat_id=entry.chat_id,  # type: ignore[attr-defined]
                project_root=project_dir,
            ),
            return_exceptions=True,
        )

        member_count: int | None = None
        if isinstance(count_result, int):
            member_count = count_result
        elif isinstance(count_result, str) and count_result.isdigit():
            member_count = int(count_result)

        title = entry.title  # type: ignore[attr-defined]
        chat_type = entry.chat_type  # type: ignore[attr-defined]
        if isinstance(chat_result, dict):
            remote_title = str(chat_result.get("title") or "").strip()
            remote_type = str(chat_result.get("type") or "").strip()
            if remote_title and title in {"", "Unknown Group", entry.chat_id}:  # type: ignore[attr-defined]
                title = remote_title
            if remote_type and not chat_type:
                chat_type = remote_type

        if member_count is None and title == entry.title and chat_type == entry.chat_type:  # type: ignore[attr-defined]
            return entry
        return entry.model_copy(update={  # type: ignore[attr-defined]
            "title": title,
            "chat_type": chat_type,
            "member_count": member_count,
        })

    return list(await asyncio.gather(*(_enrich(entry) for entry in entries)))


async def _load_group_transcript(chat_id: str) -> tuple[object, list[object]]:
    from we0_agent.core.im.store import IMBindingStore
    from we0_agent.core.project.bootstrap import instance_bootstrap
    from we0_agent.core.project.instance import Instance
    from we0_agent.core.session.session import Session

    binding = None
    for b in await IMBindingStore.list():
        if b.platform == "telegram" and b.chat_id == str(chat_id) and str(b.chat_id).startswith("-"):
            binding = b
            break
    if binding is None:
        raise click.ClickException(f"group not found: {chat_id}")

    async def _run():
        row = await Session.get(binding.session_id)
        messages = await Session.stream_messages(binding.session_id)
        return row, messages

    row, messages = await Instance.provide(binding.project_dir, _run, init=instance_bootstrap)
    return row, messages


# ── im group ──────────────────────────────────────────────

@click.group()
def channel() -> None:
    """Run IM channel integrations."""


@channel.command("telegram")
def im_telegram() -> None:
    """Run Telegram IM adapter with static config."""
    from we0_agent.core.im.runner import run_telegram_service
    from we0_agent.core.log import LOG_FILE
    from we0_agent.core.utils.stderr_redirect import redirect_stderr_to_logger

    click.echo(f"Main log: {LOG_FILE}")
    redirect_stderr_to_logger()
    asyncio.run(run_telegram_service())


# ── dm command ──────────────────────────────────────────────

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
    from we0_agent.core.im.telegram_actions import TelegramNativeControl

    if len(ctx.args) < 2:
        raise click.UsageError('usage: alma dm <userId> "message"')

    user_id, text = ctx.args[0], ctx.args[1]

    async def _run() -> str:
        await TelegramNativeControl.send_message_from_settings(
            chat_id=user_id,
            text=text,
            project_root=project_dir,
        )
        return "ok"

    AlmaCliRuntime.invoke(_run)


# ── msg group ──────────────────────────────────────────────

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
    from we0_agent.core.im.telegram_actions import TelegramNativeControl

    if len(ctx.args) < 3:
        raise click.UsageError("usage: alma msg react <chatId> <messageId> <emoji>")

    chat_id, message_id, emoji = ctx.args[:3]

    async def _run() -> str:
        await TelegramNativeControl.react_from_settings(
            chat_id=chat_id,
            message_id=message_id,
            emoji=emoji,
            project_root=project_dir,
        )
        return "ok"

    AlmaCliRuntime.invoke(_run)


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
    from we0_agent.core.im.telegram_actions import TelegramNativeControl

    if len(ctx.args) < 2:
        raise click.UsageError("usage: alma msg sticker <chatId> <sticker_file_id>")

    chat_id, sticker_file_id = ctx.args[:2]

    async def _run() -> str:
        await TelegramNativeControl.send_sticker_from_settings(
            chat_id=chat_id,
            sticker_file_id=sticker_file_id,
            thread_id=thread_id,
            reply_to_message_id=reply_to_message_id,
            project_root=project_dir,
        )
        return "ok"

    AlmaCliRuntime.invoke(_run)


@msg.command("sticker-find")
@alma_async_command()
@click.argument("query")
@click.option("--limit", default=10, type=int, show_default=True)
async def msg_sticker_find(query: str, limit: int) -> str:
    """Search cached Telegram stickers by emoji."""
    from we0_agent.core.im.telegram_actions import TelegramNativeControl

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


# ── group group ──────────────────────────────────────────────

@click.group()
def group() -> None:
    """Telegram group operations."""


@group.command("list")
@alma_async_command()
@click.option("--project-dir", default=".", show_default=True)
async def group_list(project_dir: str) -> str:
    """List known Telegram groups from file-backed Alma logs."""
    from we0_agent.core.im.store import IMBindingStore
    from we0_agent.core.storage.group_log_storage import GroupDirectoryEntry, GroupLogStorage

    if entries := await GroupLogStorage.list_groups():
        entries = await _enrich_group_entries_with_remote_info(entries, project_dir=project_dir)
        return _format_group_directory(entries)

    groups = [
        binding
        for binding in await IMBindingStore.list()
        if binding.platform == "telegram" and str(binding.chat_id).startswith("-")
    ]
    if not groups:
        return "(empty)"
    directory_entries = await _enrich_group_entries_with_remote_info([
        GroupDirectoryEntry(
            chat_id=binding.chat_id,
            title=binding.chat_id,
            member_count=None,
        )
        for binding in groups
    ], project_dir=project_dir)
    return _format_group_directory(directory_entries)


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
    from we0_agent.core.im.telegram_actions import TelegramNativeControl

    if len(ctx.args) < 2:
        raise click.UsageError('usage: alma group send <chatId> "message"')

    chat_id, text = ctx.args[0], ctx.args[1]

    async def _run() -> str:
        await TelegramNativeControl.send_message_from_settings(
            chat_id=chat_id,
            text=text,
            thread_id=thread_id,
            reply_to_message_id=reply_to_message_id,
            project_root=project_dir,
        )
        return "ok"

    AlmaCliRuntime.invoke(_run)


@group.command(
    "pin",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--disable-notification", is_flag=True, default=False)
@click.option("--project-dir", default=".", show_default=True)
def group_pin(ctx: click.Context, disable_notification: bool, project_dir: str) -> None:
    """Pin one Telegram group message."""
    from we0_agent.core.im.telegram_actions import TelegramNativeControl

    if len(ctx.args) != 2:
        raise click.UsageError("usage: alma group pin <chatId> <messageId>")

    chat_id, message_id = ctx.args

    async def _run() -> str:
        await TelegramNativeControl.pin_chat_message_from_settings(
            chat_id=chat_id,
            message_id=message_id,
            disable_notification=disable_notification,
            project_root=project_dir,
        )
        return "ok"

    AlmaCliRuntime.invoke(_run)


@group.command(
    "unpin",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--project-dir", default=".", show_default=True)
def group_unpin(ctx: click.Context, project_dir: str) -> None:
    """Unpin one Telegram group message."""
    from we0_agent.core.im.telegram_actions import TelegramNativeControl

    if len(ctx.args) not in {1, 2}:
        raise click.UsageError("usage: alma group unpin <chatId> [messageId]")

    chat_id = ctx.args[0]
    message_id = ctx.args[1] if len(ctx.args) == 2 else None

    async def _run() -> str:
        await TelegramNativeControl.unpin_chat_message_from_settings(
            chat_id=chat_id,
            message_id=message_id,
            project_root=project_dir,
        )
        return "ok"

    AlmaCliRuntime.invoke(_run)


@group.command(
    "leave",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--project-dir", default=".", show_default=True)
def group_leave(ctx: click.Context, project_dir: str) -> None:
    """Leave one Telegram group."""
    from we0_agent.core.im.telegram_actions import TelegramNativeControl

    if len(ctx.args) != 1:
        raise click.UsageError("usage: alma group leave <chatId>")

    chat_id = ctx.args[0]

    async def _run() -> str:
        await TelegramNativeControl.leave_chat_from_settings(
            chat_id=chat_id,
            project_root=project_dir,
        )
        return "ok"

    AlmaCliRuntime.invoke(_run)


@group.command(
    "history",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
def group_history(ctx: click.Context) -> None:
    """Show recent messages from one Telegram group."""
    from we0_agent.core.storage.group_log_storage import GroupLogStorage

    if not ctx.args:
        raise click.UsageError("usage: alma group history <chatId> [limit]")

    chat_id = ctx.args[0]
    limit = 20
    if len(ctx.args) >= 2:
        try:
            limit = int(ctx.args[1])
        except ValueError as exc:
            raise click.ClickException("limit must be an integer") from exc

    async def _run() -> str:
        if entries := await GroupLogStorage.history(chat_id, limit=limit):
            return _format_group_log_history(entries)
        _row, messages = await _load_group_transcript(chat_id)
        return _format_group_history(messages, limit=limit)

    AlmaCliRuntime.invoke(_run)


@group.command(
    "search",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--limit", default=20, show_default=True, type=int)
@click.option("--chat-id", default=None, help="Restrict search to one Telegram group.")
def group_search(ctx: click.Context, limit: int, chat_id: str | None) -> None:
    """Search Telegram group logs."""
    from we0_agent.core.im.store import IMBindingStore
    from we0_agent.core.project.bootstrap import instance_bootstrap
    from we0_agent.core.project.instance import Instance
    from we0_agent.core.session.message import AssistantMessage, UserMessage
    from we0_agent.core.session.session import Session
    from we0_agent.core.storage.group_log_storage import GroupLogStorage

    args = list(ctx.args)
    if not args:
        raise click.UsageError("usage: alma group search [chatId] <keyword>")

    resolved_chat_id = chat_id
    if resolved_chat_id is None and len(args) >= 2 and str(args[0]).startswith("-"):
        resolved_chat_id = args.pop(0)
    keyword = " ".join(args).strip()
    if not keyword:
        raise click.ClickException("keyword cannot be empty")

    async def _run() -> str:
        if matches := await GroupLogStorage.search(keyword, limit=limit, chat_id=resolved_chat_id):
            return _format_group_search_matches(matches)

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
                text = _extract_thread_message_text(message)
                if not text or needle not in text.lower():
                    continue
                if isinstance(message.info, UserMessage):
                    label = _extract_im_sender_label(message) or "Unknown"
                elif isinstance(message.info, AssistantMessage):
                    label = "Alma"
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

    AlmaCliRuntime.invoke(_run)


@group.command(
    "context",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--limit", default=100, show_default=True, type=int, help="Recent history lines to include.")
@click.option("--project-dir", default=".", show_default=True)
def group_context(ctx: click.Context, limit: int, project_dir: str) -> None:
    """Show full Telegram group context."""
    from we0_agent.core.im.group_context import TelegramGroupContextService

    if len(ctx.args) != 1:
        raise click.UsageError("usage: alma group context <chatId>")

    chat_id = ctx.args[0]

    async def _run() -> str:
        return await TelegramGroupContextService.build_text(
            chat_id,
            history_limit=limit,
            project_root=project_dir,
        )

    AlmaCliRuntime.invoke(_run)


# ── group rules subgroup ──────────────────────────────────────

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
    from we0_agent.core.storage.group_rules_storage import GroupRulesStorage

    if len(ctx.args) != 1:
        raise click.UsageError("usage: alma group rules show <chatId>")

    chat_id = ctx.args[0]

    async def _run() -> str:
        return await GroupRulesStorage.show(chat_id)

    AlmaCliRuntime.invoke(_run)


@group_rules.command(
    "set",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
def group_rules_set(ctx: click.Context) -> None:
    """Replace all persisted rules for one group."""
    from we0_agent.core.storage.group_rules_storage import GroupRulesStorage

    if len(ctx.args) < 2:
        raise click.UsageError('usage: alma group rules set <chatId> "rule text"')

    chat_id = ctx.args[0]
    content = " ".join(ctx.args[1:]).strip()

    async def _run() -> str:
        document = await GroupRulesStorage.set(chat_id, content)
        return "ok" if not document.is_empty else "cleared"

    AlmaCliRuntime.invoke(_run)


@group_rules.command(
    "add",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
def group_rules_add(ctx: click.Context) -> None:
    """Append one persisted rule for a group."""
    from we0_agent.core.storage.group_rules_storage import GroupRulesStorage

    if len(ctx.args) < 2:
        raise click.UsageError('usage: alma group rules add <chatId> "rule text"')

    chat_id = ctx.args[0]
    content = " ".join(ctx.args[1:]).strip()

    async def _run() -> str:
        changed = await GroupRulesStorage.add(chat_id, content)
        return "ok" if changed else "duplicate"

    AlmaCliRuntime.invoke(_run)


@group_rules.command(
    "clear",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
def group_rules_clear(ctx: click.Context) -> None:
    """Clear all persisted rules for one group."""
    from we0_agent.core.storage.group_rules_storage import GroupRulesStorage

    if len(ctx.args) != 1:
        raise click.UsageError("usage: alma group rules clear <chatId>")

    chat_id = ctx.args[0]

    async def _run() -> str:
        cleared = await GroupRulesStorage.clear(chat_id)
        return "ok" if cleared else "missing"

    AlmaCliRuntime.invoke(_run)

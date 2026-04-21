"""Private chat log inspection commands."""

from __future__ import annotations

import click

from we0_agent.cli._runtime import We0CliRuntime, we0_async_command
from we0_agent.core.we0.storage.chat_log_storage import (
    ChatDirectoryEntry,
    ChatLogEntry,
    ChatLogStorage,
    ChatSearchMatch,
)


class ChatCliFormatter:
    """Typed formatting helpers for private chat log CLI output."""

    @staticmethod
    def format_chat_list(entries: list[ChatDirectoryEntry]) -> str:
        if not entries:
            return "(empty)"
        blocks: list[str] = []
        for entry in entries:
            blocks.append(We0CliRuntime.format_lines([
                ("chat_id", entry.chat_id),
                ("message_count", entry.message_count),
                ("last_active", f"{entry.last_date} {entry.last_time}"),
                ("last_sender", entry.last_sender_name),
                ("last_text", entry.last_text or "(empty)"),
            ]))
        return "\n\n".join(blocks)

    @staticmethod
    def format_history(entries: list[ChatLogEntry]) -> str:
        if not entries:
            return "(empty)"
        return "\n".join(
            f"[{index}] [{entry.sender_name}] {entry.text}"
            for index, entry in enumerate(entries, start=1)
        )

    @staticmethod
    def format_search(matches: list[ChatSearchMatch]) -> str:
        if not matches:
            return "(empty)"
        return "\n".join(match.render() for match in matches)


class ChatCliArgs:
    """Argument helpers for chat CLI parsing."""

    @staticmethod
    def require_at_least(ctx: click.Context, count: int, usage: str) -> list[str]:
        args = list(ctx.args)
        if len(args) < count:
            raise click.UsageError(usage)
        return args

    @staticmethod
    def parse_int(raw: str, *, label: str) -> int:
        try:
            return int(raw)
        except ValueError as exc:
            raise click.ClickException(f"{label} must be an integer") from exc


@click.group(invoke_without_command=True)
@click.pass_context
def chat(ctx: click.Context) -> None:
    """Inspect We0 private chat logs."""
    if ctx.invoked_subcommand is None:
        We0CliRuntime.invoke(_chat_list_text)


async def _chat_list_text() -> str:
    return ChatCliFormatter.format_chat_list(await ChatLogStorage.list_chats())


@chat.command("list")
@we0_async_command()
async def chat_list() -> str:
    """List private chats with recent activity."""
    return await _chat_list_text()


@chat.command(
    "history",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
def chat_history(ctx: click.Context) -> None:
    """Show recent messages from one private chat."""
    args = ChatCliArgs.require_at_least(ctx, 1, "usage: we0 chat history <chatId> [limit]")
    chat_id = args[0]
    limit = 20
    if len(args) >= 2:
        limit = ChatCliArgs.parse_int(args[1], label="limit")

    async def _run() -> str:
        entries = await ChatLogStorage.history(chat_id, limit=limit)
        return ChatCliFormatter.format_history(entries)

    We0CliRuntime.invoke(_run)


@chat.command(
    "search",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--limit", default=20, show_default=True, type=int)
@click.option("--chat-id", default=None, help="Restrict search to one private chat.")
def chat_search(ctx: click.Context, limit: int, chat_id: str | None) -> None:
    """Search private chat logs."""
    args = ChatCliArgs.require_at_least(ctx, 1, "usage: we0 chat search [chatId] <keyword>")

    async def _run() -> str:
        resolved_chat_id = chat_id
        resolved_args = list(args)
        if resolved_chat_id is None and len(resolved_args) >= 2:
            known_chat_ids = set(await ChatLogStorage.list_chat_ids())
            if resolved_args[0] in known_chat_ids:
                resolved_chat_id = resolved_args.pop(0)

        keyword = " ".join(resolved_args).strip()
        if not keyword:
            raise click.ClickException("keyword cannot be empty")

        matches = await ChatLogStorage.search(
            keyword,
            limit=limit,
            chat_id=resolved_chat_id,
        )
        if matches:
            return ChatCliFormatter.format_search(matches)

        target = f"{resolved_chat_id} " if resolved_chat_id else ""
        return f"No private chat matches found for: {target}{keyword}".strip()

    We0CliRuntime.invoke(_run)

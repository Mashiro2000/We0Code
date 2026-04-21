"""Formatting and loader helpers for Telegram group CLI commands."""

from __future__ import annotations

import asyncio
import re
from datetime import datetime
from types import SimpleNamespace
from typing import Sequence

import click

from we0_agent.cli._runtime import We0CliRuntime
from we0_agent.core.we0.im.models import IMConversationBinding
from we0_agent.core.we0.im.store import IMBindingStore
from we0_agent.core.we0.storage.group_log_storage import (
    GroupDirectoryEntry,
    GroupLogEntry,
    GroupSearchMatch,
)
from we0_agent.core.session.message import AssistantMessage, TextPart, UserMessage
from we0_agent.core.session.session import MessageWithParts
from we0_agent.core.session.session import Session

_SENDER_NAME_RE = re.compile(r"^Sender Name:\s*(.+)$", re.MULTILINE)
_SENDER_USERNAME_RE = re.compile(r"^Sender Username:\s*(.+)$", re.MULTILINE)


class TelegramGroupCliFormatter:
    """Typed formatting helpers for Telegram group CLI output."""

    @staticmethod
    def extract_thread_message_text(message: MessageWithParts) -> str:
        parts = [
            part.text.strip()
            for part in message.parts
            if isinstance(part, TextPart)
            and not part.synthetic
            and part.text
            and part.text.strip()
        ]
        return "\n".join(parts).strip()

    @staticmethod
    def extract_im_sender_label(message: MessageWithParts) -> str | None:
        if not isinstance(message.info, UserMessage):
            return None

        for part in message.parts:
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

    @staticmethod
    def format_last_active(timestamp: float) -> str:
        if timestamp <= 0:
            return "(unknown)"
        return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def format_group_directory(entries: Sequence[GroupDirectoryEntry]) -> str:
        if not entries:
            return "(empty)"
        chunks: list[str] = []
        for entry in entries:
            members = ", ".join(entry.known_members[:5]) or "none yet"
            chunks.append(We0CliRuntime.format_lines([
                ("title", entry.title),
                ("chat_id", entry.chat_id),
                ("type", entry.chat_type or "(unknown)"),
                ("member_count", entry.member_count if entry.member_count is not None else "(unknown)"),
                ("known_members", entry.known_member_count),
                ("members_preview", members),
                ("last_active", TelegramGroupCliFormatter.format_last_active(entry.last_active_ts)),
            ]))
        return "\n\n".join(chunks)

    @staticmethod
    def format_group_history(messages: Sequence[MessageWithParts], *, limit: int) -> str:
        visible: list[tuple[str, str]] = []
        for message in messages:
            text = TelegramGroupCliFormatter.extract_thread_message_text(message)
            if not text:
                continue
            if isinstance(message.info, UserMessage):
                label = TelegramGroupCliFormatter.extract_im_sender_label(message) or "Unknown"
            elif isinstance(message.info, AssistantMessage):
                label = "We0"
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

    @staticmethod
    def format_group_log_history(entries: Sequence[GroupLogEntry]) -> str:
        if not entries:
            return "(empty)"
        return "\n".join(
            f"[{index}] [{entry.sender_name}] {entry.text}"
            for index, entry in enumerate(entries, start=1)
        )

    @staticmethod
    def format_group_search_matches(matches: Sequence[GroupSearchMatch]) -> str:
        if not matches:
            return ""
        return "\n".join(match.render() for match in matches)


class TelegramGroupCliLoader:
    """Typed loaders for Telegram group CLI queries."""

    @staticmethod
    async def enrich_group_entries_with_remote_info(
            entries: Sequence[GroupDirectoryEntry],
            *,
            project_dir: str | None = None,
    ) -> list[GroupDirectoryEntry]:
        from we0_agent.core.we0.im.telegram_actions import TelegramNativeControl

        async def _enrich(entry: GroupDirectoryEntry) -> GroupDirectoryEntry:
            chat_result, count_result = await asyncio.gather(
                TelegramNativeControl.get_chat_from_settings(
                    chat_id=entry.chat_id,
                    project_root=project_dir,
                ),
                TelegramNativeControl.get_chat_member_count_from_settings(
                    chat_id=entry.chat_id,
                    project_root=project_dir,
                ),
                return_exceptions=True,
            )

            member_count: int | None = None
            if isinstance(count_result, int):
                member_count = count_result
            elif isinstance(count_result, str) and count_result.isdigit():
                member_count = int(count_result)

            title = entry.title
            chat_type = entry.chat_type
            if isinstance(chat_result, dict):
                remote_title = str(chat_result.get("title") or "").strip()
                remote_type = str(chat_result.get("type") or "").strip()
                if remote_title and title in {"", "Unknown Group", entry.chat_id}:
                    title = remote_title
                if remote_type and not chat_type:
                    chat_type = remote_type

            if member_count is None and title == entry.title and chat_type == entry.chat_type:
                return entry
            return entry.model_copy(update={
                "title": title,
                "chat_type": chat_type,
                "member_count": member_count,
            })

        return list(await asyncio.gather(*(_enrich(entry) for entry in entries)))

    @staticmethod
    async def load_group_transcript(chat_id: str) -> tuple[object, list[MessageWithParts]]:
        from we0_agent.core.project.bootstrap import instance_bootstrap
        from we0_agent.core.project.instance import Instance

        binding: IMConversationBinding | None = None
        for item in await IMBindingStore.list():
            if item.platform == "telegram" and item.chat_id == str(chat_id) and str(item.chat_id).startswith("-"):
                binding = item
                break
        if binding is None:
            raise click.ClickException(f"group not found: {chat_id}")

        async def _run() -> tuple[object, list[MessageWithParts]]:
            row = await Session.get(binding.session_id)
            messages = await Session.stream_messages(binding.session_id)
            return row if row is not None else SimpleNamespace(), messages

        return await Instance.provide(binding.project_dir, _run, init=instance_bootstrap)

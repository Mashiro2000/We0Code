import warnings

from typing import Any, Optional, ParamSpec, Protocol, TextIO, cast


def _ignore_warning(
        message: Warning | str,
        category: type[Warning],
        filename: str,
        lineno: int,
        file: TextIO | None = None,
        line: str | None = None,
) -> None:
    del message, category, filename, lineno, file, line


warnings.filterwarnings("ignore")
cast(Any, warnings).showwarning = _ignore_warning

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from datetime import datetime
from functools import wraps
from pathlib import Path

try:
    import litellm

    cast(Any, litellm).suppress_debug_info = True
    logging.getLogger("LiteLLM").setLevel(logging.ERROR)
except ImportError:
    pass

from we0_agent.core.log import current_log_file

import click

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.models import ProjectSettings
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.config.alma_init import ensure_alma_config
from we0_agent.core.heartbeat.service import HeartbeatService
from we0_agent.core.im.group_context import TelegramGroupContextService
from we0_agent.core.im.runner import run_telegram_service
from we0_agent.core.im.store import IMBindingStore
from we0_agent.core.im.telegram_actions import TelegramNativeControl
from we0_agent.core.memory.archive import ThreadArchiveService
from we0_agent.core.memory.service import MemoryEntry, MemoryService
from we0_agent.core.project.bootstrap import instance_bootstrap
from we0_agent.core.project.instance import Instance
from we0_agent.core.selfie.service import SelfieService
from we0_agent.core.session.message import AssistantMessage, TextPart, UserMessage
from we0_agent.core.session.session import MessageWithParts, Session
from we0_agent.core.storage import db as storage_db
from we0_agent.core.storage.emotion_storage import EmotionData, EmotionStorage, FatigueData
from we0_agent.core.storage.group_log_storage import GroupDirectoryEntry, GroupLogEntry, GroupLogStorage, \
    GroupSearchMatch
from we0_agent.core.storage.group_rules_storage import GroupRulesStorage
from we0_agent.core.storage.people_storage import PeopleStorage
from we0_agent.core.storage.soul_storage import SoulStorage
from we0_agent.core.storage.travel_storage import TravelStorage
from we0_agent.core.storage.user_profile_storage import UserProfileStorage
from we0_agent.ui.shell_app import main as legacy_shell_main

P = ParamSpec("P")
_SENDER_NAME_RE = re.compile(r"^Sender Name:\s*(.+)$", re.MULTILINE)
_SENDER_USERNAME_RE = re.compile(r"^Sender Username:\s*(.+)$", re.MULTILINE)


class AlmaCliRuntime:
    """Shared runtime helpers for Alma-style CLI commands."""

    @staticmethod
    def run(coro: Coroutine[object, object, None]) -> None:
        asyncio.run(coro)

    @staticmethod
    def ensure_ready() -> None:
        ensure_alma_config()

    @staticmethod
    def format_lines(pairs: Sequence[tuple[str, object]]) -> str:
        return "\n".join(f"{key}={value}" for key, value in pairs)

    @classmethod
    def invoke(
            cls,
            handler: Callable[[], Awaitable[Optional[str]]],
            *,
            ensure_config: bool = True,
    ) -> None:
        async def _run() -> None:
            if ensure_config:
                cls.ensure_ready()
            result = await handler()
            if result is not None:
                click.echo(result)

        cls.run(_run())

    @classmethod
    def invoke_project(
            cls,
            project_dir: str,
            handler: Callable[[], Awaitable[Optional[str]]],
            *,
            ensure_config: bool = True,
    ) -> None:
        async def _run() -> None:
            if ensure_config:
                cls.ensure_ready()
            resolved_dir = str(Path(project_dir).expanduser().resolve())
            result = await Instance.provide(resolved_dir, handler, init=instance_bootstrap)
            if result is not None:
                click.echo(result)

        cls.run(_run())


def alma_async_command(*, ensure_config: bool = True) -> Callable[
    [Callable[P, Awaitable[Optional[str]]]], Callable[P, None]]:
    """Wrap async click handlers with shared Alma config bootstrap."""

    def decorator(func: Callable[P, Awaitable[Optional[str]]]) -> Callable[P, None]:
        @wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> None:
            AlmaCliRuntime.invoke(lambda: func(*args, **kwargs), ensure_config=ensure_config)

        return wrapper

    return decorator


def _format_memory_line(entry: MemoryEntry, *, include_score: bool = False) -> str:
    prefix = f"{entry.id} [{entry.metadata.durability}]"
    if include_score:
        prefix = f"{prefix} score={entry.score:.3f}"
    return f"{prefix} {entry.content}"


def _memory_ready() -> None:
    if not MemoryService._is_memory_enabled():
        raise click.ClickException("memory is disabled; set memory.enabled=true")
    if not MemoryService.is_initialized():
        raise click.ClickException("memory service is not initialized")


def _default_user_profile_body(*, name: str, language: str) -> str:
    lines = ["# About My Human"]
    if name:
        lines.append(f"- Name: {name}")
    if language:
        lines.append(f"- Language: {language}")
    return "\n".join(lines)


def _extract_thread_message_text(message: MessageWithParts) -> str:
    parts = [
        part.text.strip()
        for part in message.parts
        if isinstance(part, TextPart)
           and not part.synthetic
           and part.text
           and part.text.strip()
    ]
    return "\n".join(parts).strip()


def _extract_im_sender_label(message: MessageWithParts) -> str | None:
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


class ThreadPreviewSessionRow(Protocol):
    id: str
    title: str
    parent_id: str | None


def _format_thread_messages_preview(
        *,
        session_row: "ThreadPreviewSessionRow",
        messages: list[MessageWithParts],
        limit: int,
) -> str:
    visible = []
    for message in messages:
        text = _extract_thread_message_text(message)
        if not text:
            continue
        if isinstance(message.info, UserMessage):
            role = "user"
        elif isinstance(message.info, AssistantMessage):
            role = "assistant"
        else:
            continue
        visible.append((role, " ".join(text.split())))

    tail = visible[-max(limit, 1):]
    header = AlmaCliRuntime.format_lines([
        ("thread_id", session_row.id),
        ("title", session_row.title),
        ("parent_id", session_row.parent_id or "(none)"),
        ("total_messages", len(visible)),
        ("showing", len(tail)),
    ])
    if not tail:
        return f"{header}\n\n(no visible text messages)"

    transcript = "\n".join(
        f"[{index}] {role}: {text}"
        for index, (role, text) in enumerate(tail, start=1)
    )
    return f"{header}\n\n{transcript}"


async def _user_show_text() -> str:
    profile = await UserProfileStorage.read()
    return profile.raw or "(empty)"


async def _soul_show_text() -> str:
    content = await SoulStorage.read()
    return content.rstrip() or "(empty)"


async def _save_settings(project_dir: str, mutate: Callable[[ProjectSettings], None]) -> str:
    settings = SettingsStore.current(project_dir)
    mutate(settings)
    SettingsStore.save(settings, project_dir)
    return "ok"


def _heartbeat_status_text() -> str:
    config = SettingsStore.current().heartbeat
    heartbeat_md = Path(Constants.PathConstants.AlmaConfigPath) / "HEARTBEAT.md"
    return AlmaCliRuntime.format_lines([
        ("enabled", str(config.enabled).lower()),
        ("interval_minutes", config.interval_minutes),
        ("active_hours", f"{config.active_hours_start}-{config.active_hours_end}"),
        ("timezone", config.timezone or "(local)"),
        ("task_review_enabled", str(config.task_review_enabled).lower()),
        ("group_patrol_enabled", str(config.group_patrol.enabled).lower()),
        ("heartbeat_md", heartbeat_md),
        ("heartbeat_md_exists", str(heartbeat_md.exists()).lower()),
    ])


async def _resolve_group_binding(chat_id: str):
    for binding in await IMBindingStore.list():
        if binding.platform != "telegram":
            continue
        if binding.chat_id != str(chat_id):
            continue
        if not str(binding.chat_id).startswith("-"):
            continue
        return binding
    return None


async def _load_group_transcript(chat_id: str) -> tuple[object, list[MessageWithParts]]:
    binding = await _resolve_group_binding(chat_id)
    if binding is None:
        raise click.ClickException(f"group not found: {chat_id}")

    async def _run():
        row = await Session.get(binding.session_id)
        messages = await Session.stream_messages(binding.session_id)
        return row, messages

    row, messages = await Instance.provide(binding.project_dir, _run, init=instance_bootstrap)
    return row, messages


def _format_group_history(messages: list[MessageWithParts], *, limit: int) -> str:
    visible: list[tuple[str, str]] = []
    for message in messages:
        text = _extract_thread_message_text(message)
        if not text:
            continue
        if isinstance(message.info, UserMessage):
            label = _extract_im_sender_label(message) or "Unknown"
        elif isinstance(message.info, AssistantMessage):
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


def _format_group_log_history(entries: list[GroupLogEntry]) -> str:
    if not entries:
        return "(empty)"
    return "\n".join(
        f"[{index}] [{entry.sender_name}] {entry.text}"
        for index, entry in enumerate(entries, start=1)
    )


def _format_group_directory(entries: list[GroupDirectoryEntry]) -> str:
    if not entries:
        return "(empty)"
    chunks: list[str] = []
    for entry in entries:
        members = ", ".join(entry.known_members[:5]) or "none yet"
        chunks.append(AlmaCliRuntime.format_lines([
            ("title", entry.title),
            ("chat_id", entry.chat_id),
            ("type", entry.chat_type or "(unknown)"),
            ("member_count", entry.member_count if entry.member_count is not None else "(unknown)"),
            ("known_members", entry.known_member_count),
            ("members_preview", members),
            ("last_active", _format_last_active(entry.last_active_ts)),
        ]))
    return "\n\n".join(chunks)


async def _enrich_group_entries_with_remote_info(
        entries: list[GroupDirectoryEntry],
        *,
        project_dir: str | None = None,
) -> list[GroupDirectoryEntry]:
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


def _format_group_search_matches(matches: list[GroupSearchMatch]) -> str:
    if not matches:
        return ""
    return "\n".join(match.render() for match in matches)


def _format_last_active(timestamp: float) -> str:
    if timestamp <= 0:
        return "(unknown)"
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")


@click.group(invoke_without_command=True)
@click.pass_context
@click.option("--resume", default=None, help="恢复已有会话的 session ID")
def cli(ctx: click.Context, resume: str | None) -> None:
    """we0-agent — AI 编程助手"""
    if ctx.invoked_subcommand is None:
        from we0_agent.core.utils.stderr_redirect import redirect_stderr_to_logger

        redirect_stderr_to_logger()
        asyncio.run(legacy_shell_main(resume))


@cli.group()
def emotion() -> None:
    """Manage Alma emotion state."""


@emotion.command("status")
@alma_async_command()
async def emotion_status() -> str:
    """Show current base emotion and fatigue."""
    base = await EmotionStorage.read_base()
    fatigue = await EmotionStorage.read_fatigue()
    return AlmaCliRuntime.format_lines([
        ("mood", base.mood),
        ("energy", base.energy),
        ("valence", base.valence),
        ("description", base.description or "(empty)"),
        ("fatigue", fatigue.fatigue),
        ("manual_sleep", str(fatigue.manual_sleep).lower()),
    ])


@emotion.command("set-base")
@alma_async_command()
@click.argument("mood")
@click.argument("energy", type=int)
@click.argument("valence", type=int)
@click.argument("reason", required=False, default="")
async def emotion_set_base(mood: str, energy: int, valence: int, reason: str) -> str:
    """Update base emotion."""
    await EmotionStorage.write_base(EmotionData(
        mood=mood,
        energy=energy,
        valence=valence,
        description=reason,
    ))
    return "ok"


@emotion.command("set-context")
@alma_async_command()
@click.argument("context_key")
@click.argument("mood")
@click.argument("valence", type=int)
@click.argument("trigger", required=False, default="")
async def emotion_set_context(context_key: str, mood: str, valence: int, trigger: str) -> str:
    """Update one chat-scoped context emotion."""
    await EmotionStorage.write_context(
        context_key,
        EmotionData(
            mood=mood,
            energy=5,
            valence=valence,
            description=trigger,
        ),
    )
    return "ok"


@emotion.command("clear-context")
@alma_async_command()
@click.argument("context_key")
async def emotion_clear_context(context_key: str) -> str:
    """Remove one chat-scoped context emotion."""
    deleted = await EmotionStorage.delete_context(context_key)
    return "ok" if deleted else "not_found"


@cli.command("fatigue")
@alma_async_command()
async def fatigue_status() -> str:
    """Show fatigue state."""
    fatigue = await EmotionStorage.read_fatigue()
    return AlmaCliRuntime.format_lines([
        ("fatigue", fatigue.fatigue),
        ("manual_sleep", str(fatigue.manual_sleep).lower()),
    ])


@cli.command("sleep")
@alma_async_command()
async def sleep_cmd() -> str:
    """Enter manual sleep mode."""
    fatigue = await EmotionStorage.read_fatigue()
    await EmotionStorage.write_fatigue(FatigueData(
        fatigue=max(fatigue.fatigue, 75),
        manual_sleep=True,
    ))
    return "ok"


@cli.command("wake")
@alma_async_command()
async def wake_cmd() -> str:
    """Exit manual sleep mode."""
    fatigue = await EmotionStorage.read_fatigue()
    await EmotionStorage.write_fatigue(FatigueData(
        fatigue=fatigue.fatigue,
        manual_sleep=False,
    ))
    return "ok"


@cli.command("rest")
@alma_async_command()
async def rest_cmd() -> str:
    """Fully recover fatigue."""
    await EmotionStorage.write_fatigue(FatigueData(fatigue=0, manual_sleep=False))
    return "ok"


@cli.group()
def travel() -> None:
    """Manage Alma travel state."""


@travel.command("status")
@alma_async_command()
async def travel_status() -> str:
    """Show current travel status."""
    status = await TravelStorage.read_status()
    return AlmaCliRuntime.format_lines([
        ("traveling", str(status.traveling).lower()),
        ("destination", status.destination or "(none)"),
        ("day", status.day),
        ("budget", status.budget),
        ("mood", status.mood),
        ("departed_at", status.departed_at or "(none)"),
        ("events", len(status.events)),
    ])


@travel.command("go")
@alma_async_command()
@click.argument("destination")
@click.option("--budget", default=5000, type=int, show_default=True)
async def travel_go(destination: str, budget: int) -> str:
    """Start a new trip."""
    await TravelStorage.go(destination, budget)
    return "ok"


@travel.command("event")
@alma_async_command()
@click.argument("summary")
async def travel_event(summary: str) -> str:
    """Append a travel event."""
    await TravelStorage.add_event(summary)
    return "ok"


@travel.command("advance")
@alma_async_command()
async def travel_advance() -> str:
    """Advance travel to the next day."""
    await TravelStorage.advance_day()
    return "ok"


@travel.command("home")
@alma_async_command()
async def travel_home() -> str:
    """Finish the current trip."""
    await TravelStorage.go_home()
    return "ok"


@cli.group()
def people() -> None:
    """Manage Alma people profiles."""


@people.command("list")
@alma_async_command()
async def people_list() -> str:
    """List known people profiles."""
    profiles = await PeopleStorage.list_profiles()
    return "(empty)" if not profiles else "\n".join(profile.name for profile in profiles)


@people.command("show")
@alma_async_command()
@click.argument("name")
async def people_show(name: str) -> str:
    """Show one people profile."""
    profile = await PeopleStorage.read(name)
    if profile is None:
        raise click.ClickException(f"profile not found: {name}")
    return profile.content.rstrip()


@people.command("append")
@alma_async_command()
@click.argument("name")
@click.argument("fact")
async def people_append(name: str, fact: str) -> str:
    """Append one observed fact to a people profile."""
    changed = await PeopleStorage.append_fact(name, fact)
    return "ok" if changed else "duplicate"


@people.command("set")
@alma_async_command()
@click.argument("name")
@click.argument("content")
async def people_set(name: str, content: str) -> str:
    """Overwrite one people profile."""
    await PeopleStorage.write(name, content)
    return "ok"


@people.command("delete")
@alma_async_command()
@click.argument("name")
async def people_delete(name: str) -> str:
    """Delete one people profile."""
    deleted = await PeopleStorage.delete(name)
    return "ok" if deleted else "missing"


@cli.group(invoke_without_command=True)
@click.pass_context
def user(ctx: click.Context) -> None:
    """Manage Alma owner profile."""
    if ctx.invoked_subcommand is None:
        AlmaCliRuntime.invoke(_user_show_text)


@user.command("status")
@alma_async_command()
async def user_status() -> str:
    """Show canonical USER.md status."""
    profile = await UserProfileStorage.read()
    frontmatter = profile.frontmatter
    return AlmaCliRuntime.format_lines([
        ("path", profile.path),
        ("configured", str(profile.is_configured).lower()),
        ("name", frontmatter.get("name", "(unset)")),
        ("language", frontmatter.get("language", "(unset)")),
        ("telegram_id", frontmatter.get("telegram_id", "(unset)")),
        ("telegram_username", frontmatter.get("telegram_username", "(unset)")),
        ("discord_id", frontmatter.get("discord_id", "(unset)")),
        ("discord_username", frontmatter.get("discord_username", "(unset)")),
        ("feishu_id", frontmatter.get("feishu_id", "(unset)")),
        ("feishu_username", frontmatter.get("feishu_username", "(unset)")),
        ("username", frontmatter.get("username", "(unset)")),
    ])


@user.command("show")
@alma_async_command()
async def user_show() -> str:
    """Show raw USER.md."""
    return await _user_show_text()


@user.command("set")
@alma_async_command()
@click.argument("content", required=False)
@click.option("--name", default="", help="Owner name.")
@click.option("--language", default="", help="Preferred language.")
@click.option("--telegram-id", default="", help="Telegram numeric user id.")
@click.option("--telegram-username", default="", help="Telegram username.")
@click.option("--discord-id", default="", help="Discord user id.")
@click.option("--discord-username", default="", help="Discord username.")
@click.option("--feishu-id", default="", help="Feishu user id.")
@click.option("--feishu-username", default="", help="Feishu username.")
@click.option("--username", default="", help="Platform username.")
@click.option("--body", default="", help="Full markdown body. Defaults to # About My Human.")
async def user_set(
        content: str | None,
        name: str,
        language: str,
        telegram_id: str,
        telegram_username: str,
        discord_id: str,
        discord_username: str,
        feishu_id: str,
        feishu_username: str,
        username: str,
        body: str,
) -> str:
    """Write USER.md from raw content or merge structured fields."""
    has_structured_updates = any(
        value.strip()
        for value in [
            name,
            language,
            telegram_id,
            telegram_username,
            discord_id,
            discord_username,
            feishu_id,
            feishu_username,
            username,
            body,
        ]
    )
    if content is not None and has_structured_updates:
        raise click.ClickException("pass either raw content or structured flags, not both")
    if content is not None:
        await UserProfileStorage.write_raw(content)
        return "ok"

    profile = await UserProfileStorage.read()
    frontmatter = dict(profile.frontmatter)

    updates = {
        "name": name,
        "language": language,
        "telegram_id": telegram_id,
        "telegram_username": telegram_username,
        "discord_id": discord_id,
        "discord_username": discord_username,
        "feishu_id": feishu_id,
        "feishu_username": feishu_username,
        "username": username,
    }
    frontmatter.update({key: value for key, value in updates.items() if value.strip()})

    final_name = frontmatter.get("name", "")
    final_language = frontmatter.get("language", "")
    final_body = body.strip() or profile.body or _default_user_profile_body(
        name=final_name,
        language=final_language,
    )

    await UserProfileStorage.write(frontmatter=frontmatter, body=final_body)
    return "ok"


@cli.group(invoke_without_command=True)
@click.pass_context
def soul(ctx: click.Context) -> None:
    """Manage Alma self-identity."""
    if ctx.invoked_subcommand is None:
        AlmaCliRuntime.invoke(_soul_show_text)


@soul.command("show")
@alma_async_command()
async def soul_show() -> str:
    """Show raw SOUL.md."""
    return await _soul_show_text()


@soul.command("set")
@alma_async_command()
@click.argument("content")
async def soul_set(content: str) -> str:
    """Overwrite SOUL.md."""
    await SoulStorage.write(content)
    return "ok"


@soul.command("append-trait")
@alma_async_command()
@click.argument("description")
async def soul_append_trait(description: str) -> str:
    """Append one evolved personality trait to SOUL.md."""
    changed = await SoulStorage.append_trait(description)
    return "ok" if changed else "duplicate"


@cli.group()
def memory() -> None:
    """Manage Alma semantic memory."""


@memory.command("list")
@click.option("--project-dir", default=".", show_default=True)
@click.option("--limit", default=100, type=int, show_default=True)
@click.option("--offset", default=0, type=int, show_default=True)
@click.option("--session-id", default=None)
def memory_list(project_dir: str, limit: int, offset: int, session_id: str | None) -> None:
    """List memories for the current project."""

    async def _run() -> str:
        _memory_ready()
        items = await MemoryService.get_all(limit=limit, offset=offset, session_id=session_id)
        if not items:
            return "(empty)"
        return "\n".join(_format_memory_line(entry) for entry in items)

    AlmaCliRuntime.invoke_project(project_dir, _run)


@memory.command("show")
@click.argument("memory_id")
@click.option("--project-dir", default=".", show_default=True)
def memory_show(memory_id: str, project_dir: str) -> None:
    """Show one memory in detail."""

    async def _run() -> str:
        _memory_ready()
        entry = await MemoryService.get(memory_id)
        if entry is None:
            raise click.ClickException(f"memory not found: {memory_id}")
        return "\n".join([
            f"id={entry.id}",
            f"content={entry.content}",
            f"durability={entry.metadata.durability}",
            f"source={entry.metadata.source}",
            f"tags={','.join(entry.metadata.tags) if entry.metadata.tags else '(none)'}",
            f"importance={entry.metadata.importance}",
            f"access_count={entry.metadata.access_count}",
            f"last_accessed_at={entry.metadata.last_accessed_at or '(none)'}",
            f"created_at={entry.created_at}",
            f"updated_at={entry.updated_at}",
            f"metadata_json={json.dumps(entry.metadata.model_dump(), ensure_ascii=False)}",
        ])

    AlmaCliRuntime.invoke_project(project_dir, _run)


@memory.command("search")
@click.argument("query")
@click.option("--project-dir", default=".", show_default=True)
@click.option("--limit", default=5, type=int, show_default=True)
@click.option("--threshold", default=None, type=float)
@click.option("--session-id", default=None)
@click.option("--tag", "tags", multiple=True)
def memory_search(
        query: str,
        project_dir: str,
        limit: int,
        threshold: float | None,
        session_id: str | None,
        tags: tuple[str, ...],
) -> None:
    """Semantic search memories."""

    async def _run() -> str:
        _memory_ready()
        results = await MemoryService.search(
            query,
            limit=limit,
            threshold=(
                threshold
                if threshold is not None
                else SettingsStore.current().memory.similarity_threshold
            ),
            session_id=session_id,
            tags=list(tags) if tags else None,
        )
        if not results:
            return f"No memories found for: {query}"
        return "\n".join(_format_memory_line(entry, include_score=True) for entry in results)

    AlmaCliRuntime.invoke_project(project_dir, _run)


@memory.command("add")
@click.argument("content")
@click.option("--project-dir", default=".", show_default=True)
@click.option(
    "--durability",
    default="permanent",
    type=click.Choice(["permanent", "temporary"], case_sensitive=False),
    show_default=True,
)
def memory_add(content: str, project_dir: str, durability: str) -> None:
    """Add a memory explicitly."""

    async def _run() -> str:
        _memory_ready()
        entry = await MemoryService.add(
            content.strip(),
            metadata={"source": "manual", "durability": durability.lower()},
        )
        return f"ok id={entry.id}"

    AlmaCliRuntime.invoke_project(project_dir, _run)


@memory.command("update")
@click.argument("memory_id")
@click.argument("content")
@click.option("--project-dir", default=".", show_default=True)
@click.option(
    "--durability",
    default=None,
    type=click.Choice(["permanent", "temporary"], case_sensitive=False),
)
def memory_update(
        memory_id: str,
        content: str,
        project_dir: str,
        durability: str | None,
) -> None:
    """Update an existing memory."""

    async def _run() -> str:
        _memory_ready()
        metadata = {"durability": durability.lower()} if durability else None
        entry = await MemoryService.update(memory_id, content.strip(), metadata=metadata)
        if entry is None:
            raise click.ClickException(f"memory not found: {memory_id}")
        return f"ok id={entry.id}"

    AlmaCliRuntime.invoke_project(project_dir, _run)


@memory.command("delete")
@click.argument("memory_id")
@click.option("--project-dir", default=".", show_default=True)
def memory_delete(memory_id: str, project_dir: str) -> None:
    """Delete one memory by ID."""

    async def _run() -> str:
        _memory_ready()
        deleted = await MemoryService.delete(memory_id)
        return "ok" if deleted else "missing"

    AlmaCliRuntime.invoke_project(project_dir, _run)


@memory.command("stats")
@click.option("--project-dir", default=".", show_default=True)
def memory_stats(project_dir: str) -> None:
    """Show memory stats for the current project."""

    async def _run() -> str:
        _memory_ready()
        current_model = MemoryService._load_embedding_config().model
        stored_model = await MemoryService.get_stored_embedding_model()
        stats = await MemoryService.get_stats()
        return AlmaCliRuntime.format_lines([
            ("count", stats["total"]),
            ("current_embedding_model", current_model),
            ("stored_embedding_model", stored_model or "(unset)"),
            ("embedding_model_changed", str(await MemoryService.has_embedding_model_changed()).lower()),
            ("by_source", json.dumps(stats["by_source"], ensure_ascii=False)),
            ("by_session", json.dumps(stats["by_session"], ensure_ascii=False)),
        ])

    AlmaCliRuntime.invoke_project(project_dir, _run)


@memory.command("rebuild")
@click.option("--project-dir", default=".", show_default=True)
def memory_rebuild(project_dir: str) -> None:
    """Rebuild all memory embeddings for the current project."""

    async def _run() -> str:
        _memory_ready()
        result = await MemoryService.rebuild_embeddings()
        if not result.get("success"):
            raise click.ClickException(str(result.get("error") or "rebuild failed"))
        return "ok"

    AlmaCliRuntime.invoke_project(project_dir, _run)


@memory.command("archive")
@click.option("--project-dir", default=".", show_default=True)
def memory_archive(project_dir: str) -> None:
    """Archive all threads to markdown under threads/."""

    async def _run() -> str:
        archived = await ThreadArchiveService.archive_all()
        return f"ok archived={archived}"

    AlmaCliRuntime.invoke_project(project_dir, _run)


@memory.command("grep")
@click.argument("keyword")
@click.option("--project-dir", default=".", show_default=True)
@click.option("--limit", default=20, type=int, show_default=True)
def memory_grep(keyword: str, project_dir: str, limit: int) -> None:
    """Keyword search through archived conversations."""

    async def _run() -> str:
        await ThreadArchiveService.archive_all()
        matches = await ThreadArchiveService.grep(keyword, limit=limit)
        if not matches:
            return f"No archive matches found for: {keyword}"
        return "\n".join(
            f"{match.path}:{match.line_number}: {match.line}"
            for match in matches
        )

    AlmaCliRuntime.invoke_project(project_dir, _run)


@cli.group()
def thread() -> None:
    """Inspect Alma conversation threads."""


@thread.command("messages")
@click.argument("session_id")
@click.option("--project-dir", default=".", show_default=True)
@click.option("--limit", default=20, type=int, show_default=True)
def thread_messages(session_id: str, project_dir: str, limit: int) -> None:
    """Show recent text messages from one thread."""

    async def _run() -> str:
        row = await Session.get(session_id)
        if row is None:
            raise click.ClickException(f"thread not found: {session_id}")

        messages = await Session.stream_messages(session_id)
        return _format_thread_messages_preview(
            session_row=row,
            messages=messages,
            limit=limit,
        )

    AlmaCliRuntime.invoke_project(project_dir, _run)


@cli.group()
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


@cli.group()
def selfie() -> None:
    """Manage Alma selfie generation and album state."""


@selfie.command("take")
@alma_async_command()
@click.argument("prompt")
@click.option("--nsfw", is_flag=True, default=False, help="Reserved flag for future backend routing.")
@click.option("--output", "output_path", default=None, help="Optional output image path.")
async def selfie_take(prompt: str, nsfw: bool, output_path: str | None) -> str:
    """Generate one placeholder selfie image."""
    try:
        artifact = await SelfieService.take(prompt, nsfw=nsfw, output_path=output_path)
        return artifact.path
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc


@selfie.command("save")
@alma_async_command()
@click.argument("path")
async def selfie_save(path: str) -> str:
    """Save an approved selfie into the album."""
    try:
        return await SelfieService.save(path)
    except (FileNotFoundError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc


@selfie.command("list")
@alma_async_command()
async def selfie_list() -> str | None:
    """List saved selfie album paths."""
    items = await SelfieService.list_album()
    return "\n".join(items) if items else None


@selfie.command("latest")
@alma_async_command()
async def selfie_latest() -> str:
    """Return the latest saved selfie path."""
    latest = await SelfieService.latest_album()
    if latest is None:
        raise click.ClickException("selfie album is empty")
    return latest


@selfie.command("count")
@alma_async_command()
async def selfie_count() -> str:
    """Count saved selfies in the album."""
    return str(await SelfieService.count_album())


@cli.group()
def heartbeat() -> None:
    """Manage Alma heartbeat."""


@heartbeat.command("status")
@alma_async_command()
async def heartbeat_status() -> str:
    """Show heartbeat configuration."""
    return _heartbeat_status_text()


@heartbeat.command("config")
@alma_async_command()
async def heartbeat_config() -> str:
    """Alias for heartbeat status."""
    return _heartbeat_status_text()


@heartbeat.command("enable")
@alma_async_command()
@click.option("--project-dir", default=".", show_default=True)
async def heartbeat_enable(project_dir: str) -> str:
    """Enable heartbeat in project settings."""
    return await _save_settings(project_dir, lambda settings: setattr(settings.heartbeat, "enabled", True))


@heartbeat.command("disable")
@alma_async_command()
@click.option("--project-dir", default=".", show_default=True)
async def heartbeat_disable(project_dir: str) -> str:
    """Disable heartbeat in project settings."""
    return await _save_settings(project_dir, lambda settings: setattr(settings.heartbeat, "enabled", False))


@heartbeat.command("interval")
@alma_async_command()
@click.argument("minutes", type=int)
@click.option("--project-dir", default=".", show_default=True)
async def heartbeat_interval(minutes: int, project_dir: str) -> str:
    """Set heartbeat interval in minutes."""
    if minutes <= 0:
        raise click.ClickException("interval must be > 0")
    return await _save_settings(
        project_dir,
        lambda settings: setattr(settings.heartbeat, "interval_minutes", minutes),
    )


@heartbeat.group("patrol")
def heartbeat_patrol() -> None:
    """Manage heartbeat group patrol."""


@heartbeat_patrol.command("enable")
@alma_async_command()
@click.option("--project-dir", default=".", show_default=True)
async def heartbeat_patrol_enable(project_dir: str) -> str:
    """Enable heartbeat group patrol."""
    return await _save_settings(
        project_dir,
        lambda settings: setattr(settings.heartbeat.group_patrol, "enabled", True),
    )


@heartbeat_patrol.command("disable")
@alma_async_command()
@click.option("--project-dir", default=".", show_default=True)
async def heartbeat_patrol_disable(project_dir: str) -> str:
    """Disable heartbeat group patrol."""
    return await _save_settings(
        project_dir,
        lambda settings: setattr(settings.heartbeat.group_patrol, "enabled", False),
    )


@heartbeat_patrol.command("config")
@alma_async_command()
async def heartbeat_patrol_config() -> str:
    """Show heartbeat group patrol settings."""
    patrol = SettingsStore.current().heartbeat.group_patrol
    return AlmaCliRuntime.format_lines([
        ("enabled", str(patrol.enabled).lower()),
        ("cooldown_minutes", patrol.cooldown_minutes),
        ("quiet_minutes", patrol.quiet_minutes),
        ("max_groups_per_tick", patrol.max_groups_per_tick),
    ])


@heartbeat.command("tick")
@alma_async_command(ensure_config=False)
@click.argument("session_id")
@click.option("--project-dir", default=".", show_default=True, help="Project directory for the target session.")
async def heartbeat_tick(session_id: str, project_dir: str) -> str:
    """Run one heartbeat cycle immediately for an existing IM session."""
    resolved_dir = str(Path(project_dir).expanduser().resolve())

    async def _tick() -> None:
        await storage_db.init()
        service = HeartbeatService.get_or_create(project_dir=resolved_dir, session_id=session_id)
        await service.tick_once(force=True)

    await Instance.provide(resolved_dir, _tick, init=instance_bootstrap)
    return "ok"


@cli.command(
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


@cli.group()
def group() -> None:
    """Telegram group operations."""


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


@group.command("list")
@alma_async_command()
@click.option("--project-dir", default=".", show_default=True)
async def group_list(project_dir: str) -> str:
    """List known Telegram groups from file-backed Alma logs."""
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
    "pin",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
@click.pass_context
@click.option("--disable-notification", is_flag=True, default=False)
@click.option("--project-dir", default=".", show_default=True)
def group_pin(ctx: click.Context, disable_notification: bool, project_dir: str) -> None:
    """Pin one Telegram group message."""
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
    """Search Telegram group logs. Supports `alma group search <keyword>` and `alma group search <chatId> <keyword>`."""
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
    """Show full Telegram group context: metadata, admins, known members, and recent history."""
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
    if len(ctx.args) != 1:
        raise click.UsageError("usage: alma group rules clear <chatId>")

    chat_id = ctx.args[0]

    async def _run() -> str:
        cleared = await GroupRulesStorage.clear(chat_id)
        return "ok" if cleared else "missing"

    AlmaCliRuntime.invoke(_run)


@cli.group()
def im() -> None:
    """Run IM integrations."""


@cli.group()
def acp() -> None:
    """Run ACP integrations."""


@acp.command("serve")
def acp_serve() -> None:
    """Run the ACP stdio server."""
    from loguru import logger
    from we0_agent.acp.server import run_server
    from we0_agent.core.utils.stderr_redirect import redirect_stderr_to_logger

    redirect_stderr_to_logger()
    logger.info("ACP stdio server starting; log_file={}", current_log_file())
    asyncio.run(run_server())


@acp.command("demo")
@click.option(
    "--response-delay",
    default=0.05,
    show_default=True,
    type=float,
    help="Delay between streamed demo updates in seconds.",
)
def acp_demo(response_delay: float) -> None:
    """Run the legacy ACP demo server alias."""
    from we0_agent.acp.server import run_demo_server

    asyncio.run(run_demo_server(response_delay_seconds=response_delay))


@im.command("telegram")
def im_telegram() -> None:
    """Run Telegram IM adapter with static config."""
    from we0_agent.core.utils.stderr_redirect import redirect_stderr_to_logger

    click.echo(f"Main log: {current_log_file()}")
    redirect_stderr_to_logger()
    asyncio.run(run_telegram_service())


if __name__ == "__main__":
    cli()

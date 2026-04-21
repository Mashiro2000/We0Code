from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, Protocol

from we0_agent.common.domain.entities.bus_message import SessionInfo
from we0_agent.core.commands import SlashCommandParser
from we0_agent.core.session.message import FileDiff, TextPart, UserMessage
from we0_agent.core.session.revert import SessionRevert
from we0_agent.core.session.session import MessageWithParts, Session

class ShellSlashCmdFunc(Protocol):
    __name__: str
    __doc__: str | None

    def __call__(self, app: Any, args: str) -> None | Awaitable[None]:
        ...


@dataclass(frozen=True)
class SlashCommand:
    name: str
    description: str
    func: ShellSlashCmdFunc
    aliases: list[str] = field(default_factory=list)

    def slash_name(self) -> str:
        return f"/{self.name}"


class SlashCommandRegistry:
    def __init__(self) -> None:
        self._commands: dict[str, SlashCommand] = {}

    def command(
            self,
            func: ShellSlashCmdFunc | None = None,
            *,
            name: str | None = None,
            aliases: list[str] | None = None,
            description: str = "",
    ) -> Any:
        def _register(fn: ShellSlashCmdFunc) -> ShellSlashCmdFunc:
            fn_name = name or fn.__name__
            raw_doc = fn.__doc__ or ""
            doc_lines = raw_doc.strip().splitlines()
            cmd_desc = description or (doc_lines[0] if doc_lines else "")
            command = SlashCommand(
                name=fn_name,
                description=cmd_desc,
                func=fn,
                aliases=list(aliases or ()),
            )
            self._commands[command.name] = command
            for alias in command.aliases:
                self._commands[alias] = command
            return fn

        if func is not None:
            return _register(func)
        return _register

    def find_command(self, name: str) -> SlashCommand | None:
        return self._commands.get(name)

    def list_commands(self) -> list[SlashCommand]:
        seen: set[str] = set()
        result: list[SlashCommand] = []
        for command in self._commands.values():
            if command.name in seen:
                continue
            seen.add(command.name)
            result.append(command)
        return sorted(result, key=lambda command: command.name)


registry = SlashCommandRegistry()
shell_mode_registry = SlashCommandRegistry()


class ShellExit(Exception):
    pass


def parse_slash_command_call(
        text: str,
        *,
        known_command_names: Iterable[str] | None = None,
) -> tuple[str, str] | None:
    invocation = SlashCommandParser.parse(text, known_command_names=known_command_names)
    if invocation is None:
        return None
    return invocation.name, invocation.arguments


@dataclass(frozen=True)
class RewindChoice:
    message_id: str | None
    preview: str
    input_text: str
    created_at_ms: int
    current: bool = False
    additions: int = 0
    deletions: int = 0
    diffs: tuple[FileDiff, ...] = ()
    summary_available: bool = False


RewindMode = Literal["conversation", "both"]


@dataclass(frozen=True)
class RewindRequest:
    choice: RewindChoice
    mode: RewindMode | None


def _normalize_preview_text(text: str, max_len: int = 180) -> str:
    one_line = " ".join(text.split())
    if len(one_line) <= max_len:
        return one_line
    return one_line[: max_len - 1] + "…"


def _message_input_text(message: MessageWithParts) -> str:
    return "\n".join(
        part.text.rstrip()
        for part in message.parts
        if isinstance(part, TextPart) and part.text and part.text.strip() and not part.synthetic
    ).strip()


def _message_text_preview(message: MessageWithParts) -> str:
    text = _message_input_text(message)
    return _normalize_preview_text(text) if text else "(no text content)"


def _is_rewindable_user_message(message: MessageWithParts) -> bool:
    if not isinstance(message.info, UserMessage):
        return False
    return any(isinstance(part, TextPart) and not part.synthetic for part in message.parts)


def _messages_from_boundary(
        messages: list[MessageWithParts],
        message_id: str,
) -> list[MessageWithParts]:
    found = False
    selected: list[MessageWithParts] = []
    for message in messages:
        if not found and message.info.id == message_id:
            found = True
        if found:
            selected.append(message)
    return selected


def _build_rewind_choices(messages: list[MessageWithParts]) -> list[RewindChoice]:
    rewind_messages: list[RewindChoice] = []
    for message in messages:
        if not _is_rewindable_user_message(message):
            continue
        summary = message.info.summary if isinstance(message.info, UserMessage) else None
        diffs = tuple(summary.diffs) if summary is not None else ()
        rewind_messages.append(
            RewindChoice(
                message_id=message.info.id,
                preview=_message_text_preview(message),
                input_text=_message_input_text(message),
                created_at_ms=int(message.info.time.created or 0),
                additions=sum(item.additions for item in diffs),
                deletions=sum(item.deletions for item in diffs),
                diffs=diffs,
                summary_available=summary is not None,
            )
        )
    rewind_messages.append(RewindChoice(
        message_id=None,
        preview="(current)",
        input_text="",
        created_at_ms=0,
        current=True,
    ))
    return rewind_messages


async def list_rewind_choices(
        session_id: str,
        *,
        hydrate_summaries: bool = True,
        message_ids: Iterable[str] | None = None,
) -> tuple[list[RewindChoice], str | None]:
    _ = hydrate_summaries
    _ = message_ids
    row = await Session.get(session_id)
    if row is None:
        return [], None
    info = Session.from_row(row)
    messages = await Session.stream_messages(session_id)
    choices = _build_rewind_choices(messages)
    return choices, info.revert.message_id if info.revert else None


async def apply_rewind_request(session_id: str, request: RewindRequest) -> SessionInfo | None:
    choice = request.choice
    if choice.current:
        return await SessionRevert.unrevert(session_id=session_id)
    if choice.message_id is None:
        return None
    return await SessionRevert.revert(
        session_id=session_id,
        message_id=choice.message_id,
        mode=request.mode or "both",
    )


@registry.command(aliases=["quit"])
@shell_mode_registry.command(aliases=["quit"])
def exit(_app: Any, _args: str) -> None:  # noqa: A001
    """Exit the application"""
    raise ShellExit()


def _format_rewind_diff_summary(choice: RewindChoice) -> str:
    if not choice.diffs:
        return "No code changes"
    first = choice.diffs[0]
    name = Path(first.file).name or first.file
    summary = f"{name} +{first.additions} -{first.deletions}"
    if len(choice.diffs) == 1:
        return summary
    return f"{summary}  ·  +{len(choice.diffs) - 1} more"


__all__ = [
    "RewindChoice",
    "RewindMode",
    "RewindRequest",
    "ShellExit",
    "SlashCommand",
    "SlashCommandRegistry",
    "apply_rewind_request",
    "list_rewind_choices",
    "parse_slash_command_call",
    "registry",
    "shell_mode_registry",
]

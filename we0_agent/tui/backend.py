from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Protocol

from we0_agent.common.domain.entities.permission import Reply
from we0_agent.core.session.message import MessageModel
from we0_agent.core.session.btw import BtwResult
from we0_agent.tui.models import (
    EditableQueuedUserInputRecall,
    PermissionModeLabel,
    QueuedCommandPreview,
)
from we0_agent.tui.prompt import PromptMode, SlashCommandLike, UserInput


@dataclass(slots=True, frozen=True)
class CommandPaletteEntry:
    value: str
    description: str


@dataclass(slots=True, frozen=True)
class ModelPickerEntry:
    provider_id: str
    model_id: str
    description: str = ""

    @property
    def value(self) -> str:
        return f"{self.provider_id}/{self.model_id}"


class ReplBackend(Protocol):
    session_id: str | None

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    def cancel_active_turn(self) -> bool: ...

    async def should_queue_user_input(self) -> bool: ...

    async def enqueue_user_input(self, payload: UserInput) -> bool: ...

    async def submit_user_input(self, payload: UserInput) -> bool: ...

    async def reply_permission(self, request_id: str, reply: Reply, message: str | None = None) -> None: ...

    async def reply_question(self, request_id: str, answers: list[list[str]]) -> None: ...

    async def reject_question(self, request_id: str) -> None: ...

    async def snapshot(self, *, width: int = 120, viewed_session_id: str | None = None): ...

    def command_palette_lines(self, *, limit: int = 18) -> list[str]: ...

    def command_palette_entries(self, *, mode: PromptMode, limit: int = 18) -> list[CommandPaletteEntry]: ...

    def command_palette_description(self, value: str) -> str: ...

    def slash_commands_for_mode(self, mode: PromptMode) -> list[SlashCommandLike]: ...

    def queued_command_preview(self, *, limit: int = 4) -> list[QueuedCommandPreview]: ...

    def queued_command_count(self) -> int: ...

    def pop_editable_queued_user_inputs(
        self,
        *,
        current_text: str,
        current_cursor_offset: int,
    ) -> EditableQueuedUserInputRecall | None: ...

    def consume_last_shell_result(self) -> str | None: ...

    async def model_picker_entries(self) -> list[ModelPickerEntry]: ...

    async def current_session_model(self) -> MessageModel: ...

    async def set_session_model(self, model: MessageModel) -> None: ...

    async def set_permission_mode(self, permission_mode: PermissionModeLabel) -> None: ...

    async def run_btw(self, question: str, *, abort: asyncio.Event) -> BtwResult: ...

    async def run_compact(self, arguments: str) -> str | None: ...

    async def rename_current_session(self, title: str) -> str: ...

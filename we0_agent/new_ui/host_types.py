from __future__ import annotations

from collections.abc import Awaitable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

if TYPE_CHECKING:
    from we0_agent.core.session.message import MessageModel
    from we0_agent.ui.prompt import PromptMode, PromptStatus


ActivityStatus = Literal["compacting", "processing", "responding"]
PromptImagePayload = Mapping[str, object]


@runtime_checkable
class PromptInputValue(Protocol):
    @property
    def mode(self) -> PromptMode:
        raise NotImplementedError

    @property
    def command(self) -> str:
        raise NotImplementedError

    @property
    def status(self) -> PromptStatus:
        raise NotImplementedError

    @property
    def switch_session_id(self) -> str | None:
        raise NotImplementedError

    @property
    def resume_background_live_view(self) -> bool:
        raise NotImplementedError

    @property
    def override_agent(self) -> str | None:
        raise NotImplementedError

    @property
    def override_model(self) -> MessageModel | None:
        raise NotImplementedError

    @property
    def images(self) -> Sequence[PromptImagePayload]:
        raise NotImplementedError

    @property
    def system_reminders(self) -> Sequence[str]:
        raise NotImplementedError

    def __bool__(self) -> bool:
        raise NotImplementedError


@runtime_checkable
class SlashCommandLike(Protocol):
    @property
    def name(self) -> str:
        raise NotImplementedError

    @property
    def description(self) -> str:
        raise NotImplementedError

    @property
    def aliases(self) -> Sequence[str]:
        raise NotImplementedError


@runtime_checkable
class CompletionItemLike(Protocol):
    @property
    def text(self) -> str:
        raise NotImplementedError

    @property
    def display(self) -> str:
        raise NotImplementedError

    @property
    def description(self) -> str:
        raise NotImplementedError


@runtime_checkable
class BtwPanelLike(Protocol):
    @property
    def is_visible(self) -> bool:
        raise NotImplementedError

    def finish(self, answer: str | None = None) -> None:
        raise NotImplementedError

    def finish_error(self, message: str = "Failed to get answer.") -> None:
        raise NotImplementedError


@runtime_checkable
class TaskPanelControllerLike(Protocol):
    def open(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    @property
    def is_open(self) -> bool:
        raise NotImplementedError


@runtime_checkable
class McpPanelControllerLike(Protocol):
    def open(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    @property
    def is_open(self) -> bool:
        raise NotImplementedError


@runtime_checkable
class TaskSummaryStoreLike(Protocol):
    @property
    def snapshot(self) -> Any:
        raise NotImplementedError

    def refresh(self, session_id: str | None) -> Awaitable[Any]:
        raise NotImplementedError

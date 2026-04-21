from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Awaitable
from typing import TYPE_CHECKING, Any

from we0_agent.core.we0.im.background_tasks import BackgroundTaskTracker
from we0_agent.core.we0.im.models import IMConversationRef, IMHandleResult, IMInboundMessage, IMOutboundMessage, \
    IMSendResult

if TYPE_CHECKING:
    from we0_agent.core.we0.im.service import IMService


class BaseIMChannel(ABC):
    """Base adapter for one IM platform."""

    name: str = "im"
    display_name: str = "IM"

    def __init__(self) -> None:
        self._service: IMService | None = None
        self._running = False
        self._tasks: set[asyncio.Task[Any]] = set()

    def attach_service(self, service: IMService) -> None:
        self._service = service

    def detach_service(self) -> None:
        self._service = None

    async def publish_inbound(self, message: IMInboundMessage) -> IMHandleResult:
        if self._service is None:
            raise RuntimeError(f"{self.display_name} channel is not attached to IMService")
        return await self._service.handle_inbound(self, message)

    @abstractmethod
    async def start(self) -> None:
        """Connect to the IM platform and begin receiving messages."""

    @abstractmethod
    async def stop(self) -> None:
        """Stop the IM adapter and release resources."""

    @abstractmethod
    async def send(self, message: IMOutboundMessage) -> IMSendResult:
        """Send one normalized outbound message to the platform."""

    def supports_live_text_drafts(self) -> bool:
        """Whether the channel can render transient live text without sending a real message."""
        return False

    async def delete_messages(
            self,
            conversation: IMConversationRef,
            message_ids: list[str],
    ) -> int:
        """Delete previously sent platform messages when supported."""
        return 0

    @property
    def is_running(self) -> bool:
        return self._running

    def _spawn(self, coro: Awaitable[Any], *, name: str | None = None) -> asyncio.Task[Any]:
        return BackgroundTaskTracker.spawn(
            coro,
            tasks=self._tasks,
            scope=self.display_name,
            name=name,
        )

    async def _drain_tasks(self, *, cancel: bool) -> None:
        tasks = list(self._tasks)
        if cancel:
            for task in tasks:
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

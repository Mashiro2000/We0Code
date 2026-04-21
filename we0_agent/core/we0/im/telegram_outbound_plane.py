from __future__ import annotations

from contextlib import asynccontextmanager
import asyncio
from typing import AsyncIterator, Awaitable, Callable, TypeVar
from weakref import WeakKeyDictionary

from we0_agent.core.we0.im.models import IMConversationRef

T = TypeVar("T")


class TelegramOutboundPlane:
    """Shared per-chat outbound serializer for Telegram-facing delivery work."""

    _locks_by_loop: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = WeakKeyDictionary()

    @staticmethod
    def execution_key_for_conversation(conversation: IMConversationRef) -> str:
        platform = str(conversation.platform or "").strip() or "telegram"
        chat_id = str(conversation.chat_id or "").strip()
        return f"{platform}:{chat_id}"

    @staticmethod
    def execution_key_for_chat_id(chat_id: str) -> str:
        return TelegramOutboundPlane.execution_key_for_conversation(
            IMConversationRef(platform="telegram", chat_id=str(chat_id)),
        )

    @classmethod
    @asynccontextmanager
    async def conversation_lane(cls, conversation: IMConversationRef) -> AsyncIterator[None]:
        loop = asyncio.get_running_loop()
        locks = cls._locks_by_loop.setdefault(loop, {})
        lock = locks.setdefault(cls.execution_key_for_conversation(conversation), asyncio.Lock())
        async with lock:
            yield

    @classmethod
    @asynccontextmanager
    async def chat_lane(cls, chat_id: str) -> AsyncIterator[None]:
        loop = asyncio.get_running_loop()
        locks = cls._locks_by_loop.setdefault(loop, {})
        lock = locks.setdefault(cls.execution_key_for_chat_id(chat_id), asyncio.Lock())
        async with lock:
            yield

    @classmethod
    async def run_in_conversation_lane(
            cls,
            conversation: IMConversationRef,
            operation: Callable[[], Awaitable[T]],
    ) -> T:
        async with cls.conversation_lane(conversation):
            return await operation()

    @classmethod
    async def run_in_chat_lane(
            cls,
            chat_id: str,
            operation: Callable[[], Awaitable[T]],
    ) -> T:
        async with cls.chat_lane(chat_id):
            return await operation()

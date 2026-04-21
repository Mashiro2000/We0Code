from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator
from weakref import WeakKeyDictionary

from we0_agent.core.we0.im.models import IMConversationRef


class IMExecutionLaneRegistry:
    """Process-local per-chat execution lanes shared across IM and native sends."""

    _locks_by_loop: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = WeakKeyDictionary()
    _holds_by_task: WeakKeyDictionary[asyncio.Task[object], dict[str, int]] = WeakKeyDictionary()

    @classmethod
    def execution_key_for_conversation(cls, conversation: IMConversationRef) -> str:
        platform = str(conversation.platform or "").strip() or "telegram"
        chat_id = str(conversation.chat_id or "").strip()
        return f"{platform}:{chat_id}"

    @classmethod
    def telegram_execution_key(cls, chat_id: str) -> str:
        return cls.execution_key_for_conversation(
            IMConversationRef(platform="telegram", chat_id=str(chat_id)),
        )

    @classmethod
    @asynccontextmanager
    async def lock(cls, execution_key: str) -> AsyncIterator[None]:
        task = asyncio.current_task()
        normalized_key = str(execution_key)
        if task is not None:
            held = cls._holds_by_task.setdefault(task, {})
            current_count = held.get(normalized_key, 0)
            if current_count > 0:
                held[normalized_key] = current_count + 1
                try:
                    yield
                finally:
                    next_count = held.get(normalized_key, 1) - 1
                    if next_count <= 0:
                        held.pop(normalized_key, None)
                    else:
                        held[normalized_key] = next_count
                return

        loop = asyncio.get_running_loop()
        locks = cls._locks_by_loop.setdefault(loop, {})
        lock = locks.setdefault(normalized_key, asyncio.Lock())
        await lock.acquire()
        if task is not None:
            held = cls._holds_by_task.setdefault(task, {})
            held[normalized_key] = held.get(normalized_key, 0) + 1
        try:
            yield
        finally:
            if task is not None:
                held = cls._holds_by_task.get(task)
                if held is not None:
                    next_count = held.get(normalized_key, 1) - 1
                    if next_count <= 0:
                        held.pop(normalized_key, None)
                    else:
                        held[normalized_key] = next_count
            lock.release()

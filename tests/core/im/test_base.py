import asyncio

import pytest

from we0_agent.core.im.base import BaseIMChannel
from we0_agent.core.im.background_tasks import BackgroundTaskTracker
from we0_agent.core.im.models import IMOutboundMessage, IMSendResult


class _TestChannel(BaseIMChannel):
    name = "test"
    display_name = "Test"

    async def start(self) -> None:
        self._running = True

    async def stop(self) -> None:
        self._running = False

    async def send(self, message: IMOutboundMessage) -> IMSendResult:
        return IMSendResult()


@pytest.mark.asyncio
async def test_spawn_logs_background_task_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    channel = _TestChannel()
    seen: list[str] = []
    seen_exceptions: list[BaseException | None] = []

    class _Logger:
        def opt(self, *, exception=None, **kwargs):
            seen_exceptions.append(exception)
            return self

        @staticmethod
        def error(message: str, *args) -> None:
            seen.append(message.format(*args))

    async def _boom() -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("we0_agent.core.im.background_tasks.logger", _Logger())

    task = channel._spawn(_boom(), name="explode")
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert task.done()
    assert seen
    assert seen_exceptions
    assert isinstance(seen_exceptions[0], RuntimeError)
    assert "Test background task failed (task=explode, type=RuntimeError)" in seen[0]


@pytest.mark.asyncio
async def test_background_task_tracker_logs_type_for_silent_exceptions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []
    seen_exceptions: list[BaseException | None] = []

    class _SilentError(RuntimeError):
        def __str__(self) -> str:
            return ""

    class _Logger:
        def opt(self, *, exception=None, **kwargs):
            seen_exceptions.append(exception)
            return self

        @staticmethod
        def error(message: str, *args) -> None:
            seen.append(message.format(*args))

    async def _boom() -> None:
        raise _SilentError()

    monkeypatch.setattr("we0_agent.core.im.background_tasks.logger", _Logger())

    task = BackgroundTaskTracker.spawn(
        _boom(),
        tasks=set(),
        scope="Telegram",
        name="telegram-im-msg-1",
    )
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert task.done()
    assert seen
    assert seen_exceptions
    assert isinstance(seen_exceptions[0], _SilentError)
    assert "Telegram background task failed (task=telegram-im-msg-1, type=_SilentError)" in seen[0]

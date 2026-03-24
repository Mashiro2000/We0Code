from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from we0_agent.core.mcp.builtins.memory import operate_memory, recall
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.session.session import Session


@pytest.mark.asyncio
async def test_recall_is_disabled_in_incognito_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _get(_session_id: str):
        return SimpleNamespace(is_incognito=True)

    monkeypatch.setattr(Session, "get", staticmethod(_get))

    ctx = ToolContext(
        session_id="session-1",
        message_id="message-1",
        call_id="call-1",
        abort=asyncio.Event(),
        agent="alma",
    )

    result = await recall("what do you remember", ctx=ctx)

    assert getattr(result.content[0], "text", None) == (
        "Memory is disabled in this session because incognito mode is on."
    )


@pytest.mark.asyncio
async def test_operate_memory_is_disabled_in_incognito_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _get(_session_id: str):
        return SimpleNamespace(is_incognito=True)

    monkeypatch.setattr(Session, "get", staticmethod(_get))

    ctx = ToolContext(
        session_id="session-1",
        message_id="message-1",
        call_id="call-1",
        abort=asyncio.Event(),
        agent="alma",
    )

    result = await operate_memory("add", "remember this", ctx=ctx)

    assert getattr(result.content[0], "text", None) == (
        "Memory is disabled in this session because incognito mode is on."
    )

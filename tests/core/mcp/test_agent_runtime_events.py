from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from we0_agent.common.constants.constants import AgentMode
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.mcp.builtins.agent import agent_tool
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.session.message import TextPart


def _make_ctx(session_id: str) -> ToolContext:
    return ToolContext(
        session_id=session_id,
        message_id="message-1",
        call_id="call-1",
        abort=asyncio.Event(),
        agent="build",
        mode=AgentMode.TUI,
    )


@pytest.mark.asyncio
async def test_agent_tool_foreground_subagent_emits_runtime_spawned_and_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[tuple[str, Any]] = []
    ask_kwargs: dict[str, Any] = {}

    async def _noop_ask(self, *args, **kwargs):
        ask_kwargs.update(kwargs)
        return None

    async def _noop_metadata(self, *args, **kwargs):
        return None

    class _FakeWriter:
        def __init__(self, *args, **kwargs):
            self.tool_use_count = 0
            self.total_tokens = 0

        def start(self) -> None:
            return None

        def stop(self) -> None:
            return None

        async def flush(self) -> None:
            return None

    async def _fake_agent_get(name: str):
        assert name == "researcher"
        return SimpleNamespace(name="researcher", permission=None, model=None)

    async def _fake_select_model(**kwargs):
        return {"model_id": "gpt-5.4", "provider_id": "openai"}

    async def _fake_session_create(*args, **kwargs):
        return SimpleNamespace(id="child-session")

    async def _fake_resolve_prompt_parts(prompt: str):
        return [TextPart(id="part-in", session_id="child-session", message_id="message-1", text=prompt)]

    async def _fake_prompt(_input):
        return SimpleNamespace(
            parts=[
                TextPart(
                    id="part-out",
                    session_id="child-session",
                    message_id="message-2",
                    text="done",
                )
            ]
        )

    unsub = Bus.on_event(lambda msg: captured.append((msg.type, msg.payload)))
    monkeypatch.setattr(ToolContext, "tool_ask", _noop_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _noop_metadata)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.Agent.get", _fake_agent_get)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent._select_model", _fake_select_model)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.Session.create", _fake_session_create)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.Session.set_runtime_permission", AsyncMock())
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.resolve_prompt_parts", _fake_resolve_prompt_parts)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.agent.AgentOutputWriter", _FakeWriter)
    monkeypatch.setattr("we0_agent.core.session.prompt.SessionPrompt.prompt", _fake_prompt)
    try:
        result = await agent_tool(
            description="Inspect the repo",
            prompt="Map the files",
            ctx=_make_ctx("parent-session"),
            subagent_type="researcher",
        )
    finally:
        unsub()

    structured = result.structured_content
    assert isinstance(structured, dict)
    assert structured["sessionId"] == "child-session"
    assert ask_kwargs["patterns"] == ["researcher"]
    assert ask_kwargs["always"] == ["researcher"]

    event_types = [event_type for event_type, _payload in captured]
    assert event_types == [
        BusEvents.AgentRuntimeSpawned.type,
        BusEvents.AgentRuntimeClosed.type,
    ]

    spawned = captured[0][1]
    assert spawned.session_id == "child-session"
    assert spawned.parent_session_id == "parent-session"
    assert spawned.kind == "subagent"
    assert spawned.agent_type == "researcher"

    closed = captured[1][1]
    assert closed.session_id == "child-session"
    assert closed.reason == "completed"
    assert closed.final_status == "completed"
    assert closed.kind == "subagent"

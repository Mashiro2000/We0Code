from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

import we0_agent.core.background.agent_manager as agent_manager_module
from we0_agent.core.background.agent_manager import BackgroundAgentManager
from we0_agent.core.background.agent_output import AgentOutputWriter
from we0_agent.core.bus.bus import Bus
from we0_agent.core.session.message import (
    CacheTokens,
    StepFinishPart,
    TimeRangeCompacted,
    TimeStartOnly,
    Tokens,
    ToolPart,
    ToolStateCompleted,
    ToolStateRunning,
)


def _part_event(part: object) -> SimpleNamespace:
    return SimpleNamespace(payload=SimpleNamespace(part=part))


@pytest.mark.asyncio
async def test_agent_output_writer_writes_running_tool_state_and_counts_tool_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_file = tmp_path / "agent.output"
    progress_updates: list[tuple[int, int]] = []
    monkeypatch.setattr(Bus, "subscribe", staticmethod(lambda _event, _callback: (lambda: None)))
    writer = AgentOutputWriter(
        "session-1",
        str(output_file),
        on_progress=lambda tool_count, token_count: progress_updates.append((tool_count, token_count)),
    )
    writer.start()

    running = ToolPart(
        id="tool-part-1",
        session_id="session-1",
        message_id="message-1",
        call_id="call-1",
        tool="Bash",
        state=ToolStateRunning(
            input={"cmd": "echo hi"},
            title="Bash(echo hi)",
            time=TimeStartOnly(start=1),
        ),
    )
    completed = ToolPart(
        id="tool-part-1",
        session_id="session-1",
        message_id="message-1",
        call_id="call-1",
        tool="Bash",
        state=ToolStateCompleted(
            input={"cmd": "echo hi"},
            output="hi",
            title="Bash(echo hi)",
            metadata={},
            time=TimeRangeCompacted(start=1, end=2),
        ),
    )
    step_finish = StepFinishPart(
        id="step-1",
        session_id="session-1",
        message_id="message-1",
        reason="tool_result",
        tokens=Tokens(total=21),
    )

    writer._on_part_updated(_part_event(running))
    writer._on_part_updated(_part_event(completed))
    writer._on_part_updated(_part_event(step_finish))

    writer.stop()
    await writer.flush()

    content = output_file.read_text(encoding="utf-8")
    assert '"status":"running"' in content
    assert '"status":"completed"' in content
    assert progress_updates == [(1, 0), (1, 21)]


@pytest.mark.asyncio
async def test_agent_output_writer_counts_reasoning_and_cache_tokens_without_total(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_file = tmp_path / "agent.output"
    progress_updates: list[tuple[int, int]] = []
    monkeypatch.setattr(Bus, "subscribe", staticmethod(lambda _event, _callback: (lambda: None)))
    writer = AgentOutputWriter(
        "session-1",
        str(output_file),
        on_progress=lambda tool_count, token_count: progress_updates.append((tool_count, token_count)),
    )
    writer.start()

    step_finish = StepFinishPart(
        id="step-1",
        session_id="session-1",
        message_id="message-1",
        reason="stop",
        tokens=Tokens(
            total=None,
            input=100,
            output=30,
            reasoning=10,
            cache=CacheTokens(read=20, write=5),
        ),
    )

    writer._on_part_updated(_part_event(step_finish))
    writer.stop()
    await writer.flush()

    assert writer.total_tokens == 165
    assert progress_updates == [(0, 165)]


@pytest.mark.asyncio
async def test_background_agent_manager_updates_progress_before_completion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writer_instances: list[_FakeWriter] = []

    class _FakeWriter:
        def __init__(self, session_id: str, output_file: str, on_progress=None) -> None:
            self.session_id = session_id
            self.output_file = output_file
            self.on_progress = on_progress
            self.tool_use_count = 0
            self.total_tokens = 0
            writer_instances.append(self)

        def start(self) -> None:
            return None

        def stop(self) -> None:
            return None

        async def flush(self) -> None:
            return None

        def emit_progress(self, tool_use_count: int, token_count: int) -> None:
            self.tool_use_count = tool_use_count
            self.total_tokens = token_count
            if self.on_progress is not None:
                self.on_progress(tool_use_count, token_count)

    gate = asyncio.Event()

    async def _coro() -> SimpleNamespace:
        await gate.wait()
        return SimpleNamespace(parts=[])

    monkeypatch.setattr(agent_manager_module, "AgentOutputWriter", _FakeWriter)

    manager = BackgroundAgentManager(max_agents=1)
    agent = manager.register(
        agent_id="agent-1",
        session_id="session-1",
        parent_session_id="parent-1",
        agent_type="general",
        description="Inspect repo",
    )

    result = await manager.start(agent.id, _coro())
    assert result.success is True
    assert writer_instances

    writer_instances[0].emit_progress(tool_use_count=1, token_count=42)

    live_agent = manager.get(agent.id)
    assert live_agent is not None
    assert live_agent.progress.tool_use_count == 1
    assert live_agent.progress.token_count == 42

    gate.set()
    task = agent.get_task()
    assert task is not None
    await task

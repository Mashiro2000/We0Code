from __future__ import annotations

from types import SimpleNamespace

import pytest

from we0_agent.core.session.message import (
    AssistantMessage,
    MessagePath,
    TimeCreatedCompleted,
    TimeRangeCompacted,
    ToolPart,
    ToolStateCompleted,
)
from we0_agent.core.session.session import MessageWithParts, SessionHistoryStats
from we0_agent.ui.team_panel import TeamPanelStore


@pytest.mark.asyncio
async def test_team_panel_store_reuses_metrics_until_history_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = TeamPanelStore()
    row = SimpleNamespace(permission=None, revert=None, time_updated=10)
    info = SimpleNamespace(permission=None, revert=None)
    current_history = {
        "value": SessionHistoryStats(
            message_count=1,
            message_updated_at=11,
            part_count=1,
            part_updated_at=12,
        )
    }
    stream_calls: list[str] = []

    messages = [
        MessageWithParts(
            info=AssistantMessage(
                id="assistant-1",
                session_id="session-1",
                time=TimeCreatedCompleted(created=1, completed=2),
                parent_id="user-1",
                model_id="gpt-5.4",
                provider_id="openai",
                agent="default",
                path=MessagePath(cwd="/tmp", root="/tmp"),
                finish="stop",
            ),
            parts=[
                ToolPart(
                    id="tool-1",
                    session_id="session-1",
                    message_id="assistant-1",
                    call_id="call-1",
                    tool="Read",
                    state=ToolStateCompleted(
                        input={"file_path": "foo.py"},
                        output="",
                        title="Read(foo.py)",
                        time=TimeRangeCompacted(start=1, end=2),
                    ),
                )
            ],
        )
    ]

    async def _get(_session_id: str) -> object:
        return row

    async def _history_stats(_session_id: str) -> SessionHistoryStats:
        return current_history["value"]

    async def _stream_messages(session_id: str) -> list[MessageWithParts]:
        stream_calls.append(session_id)
        return messages

    monkeypatch.setattr("we0_agent.ui.team_panel.Session.get", _get)
    monkeypatch.setattr("we0_agent.ui.team_panel.Session.from_row", lambda _row: info)
    monkeypatch.setattr("we0_agent.ui.team_panel.Session.history_stats", _history_stats)
    monkeypatch.setattr("we0_agent.ui.team_panel.Session.stream_messages", _stream_messages)
    monkeypatch.setattr("we0_agent.ui.team_panel.visible_messages", lambda raw, revert=None: raw)
    monkeypatch.setattr("we0_agent.ui.team_panel.visible_token_total", lambda raw, revert=None: 42)

    first = await store._load_metrics("session-1")
    second = await store._load_metrics("session-1")

    assert stream_calls == ["session-1"]
    assert first.token_count == 42
    assert first.tool_use_count == 1
    assert first == second

    current_history["value"] = SessionHistoryStats(
        message_count=1,
        message_updated_at=11,
        part_count=1,
        part_updated_at=13,
    )

    third = await store._load_metrics("session-1")

    assert stream_calls == ["session-1", "session-1"]
    assert third.token_count == 42
    assert third.tool_use_count == 1

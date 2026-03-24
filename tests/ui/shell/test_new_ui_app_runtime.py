from __future__ import annotations

from types import SimpleNamespace

import pytest

from we0_agent.common.constants.constants import AgentMode
from we0_agent.common.domain.entities.bus_message import SessionRevert
from we0_agent.core.session.message import (
    AssistantMessage,
    FilePart,
    MessagePath,
    MessageModel,
    ReasoningPart,
    TextPart,
    TimeCreated,
    TimeCreatedCompleted,
    ToolPart,
    ToolStateCompleted,
    ToolStateRunning,
    UserMessage,
)
from we0_agent.core.session.session import MessageWithParts
from we0_agent.new_ui.app_runtime import AppRuntimeSnapshot, AppSessionRuntimeHost, RuntimeTranscriptMapper


def test_runtime_transcript_mapper_preserves_multiline_text_and_tool_parts() -> None:
    user_message = MessageWithParts(
        info=UserMessage(
            id="user-1",
            session_id="session-1",
            time=TimeCreated(created=1),
            agent="we0",
            model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
            mode=AgentMode.TUI,
        ),
        parts=[
            TextPart(
                id="part-user-1",
                session_id="session-1",
                message_id="user-1",
                text="hello\nworld",
            )
        ],
    )
    assistant_message = MessageWithParts(
        info=AssistantMessage(
            id="assistant-1",
            session_id="session-1",
            time=TimeCreatedCompleted(created=2),
            parent_id="user-1",
            model_id="gpt-5.4",
            provider_id="openai",
            agent="we0",
            path=MessagePath(cwd="/tmp", root="/tmp"),
            finish="stop",
        ),
        parts=[
            TextPart(
                id="part-assistant-1",
                session_id="session-1",
                message_id="assistant-1",
                text="reply",
            ),
            ToolPart(
                id="tool-1",
                session_id="session-1",
                message_id="assistant-1",
                call_id="call-1",
                tool="bash",
                state=ToolStateCompleted(
                    input={"cmd": "pytest"},
                    title="pytest -q",
                    output="ok",
                ),
            ),
        ],
    )

    lines = RuntimeTranscriptMapper.from_messages([user_message, assistant_message])

    assert [line.text for line in lines] == [
        "hello\nworld",
        "reply",
        "bash(pytest -q)",
        "ok",
    ]
    assert [line.source for line in lines] == [
        "user",
        "assistant",
        "assistant",
        "tool",
    ]


def test_runtime_transcript_mapper_renders_team_notice_from_synthetic_metadata() -> None:
    message = MessageWithParts(
        info=UserMessage(
            id="team-1",
            session_id="session-1",
            time=TimeCreated(created=1),
            agent="team-lead",
            model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
            variant="team_message",
            mode=AgentMode.TUI,
        ),
        parts=[
                TextPart(
                    id="part-team-0",
                    session_id="session-1",
                    message_id="team-1",
                    text="synthetic notice",
                    synthetic=True,
                    metadata={"source": "team_message"},
                ),
                TextPart(
                    id="part-team-1",
                    session_id="session-1",
                    message_id="team-1",
                text="teammate ping",
            )
        ],
    )

    lines = RuntimeTranscriptMapper.from_messages([message])

    assert len(lines) == 2
    assert lines[0].source == "team"
    assert lines[1].source == "user"
    assert lines[0].text == "synthetic notice"
    assert lines[1].text == "teammate ping"


def test_runtime_transcript_mapper_keeps_reasoning_hides_running_tool_and_renders_images() -> None:
    assistant_message = MessageWithParts(
        info=AssistantMessage(
            id="assistant-2",
            session_id="session-1",
            time=TimeCreatedCompleted(created=2),
            parent_id="user-1",
            model_id="gpt-5.4",
            provider_id="openai",
            agent="we0",
            path=MessagePath(cwd="/tmp", root="/tmp"),
            finish="stop",
        ),
        parts=[
            ReasoningPart(
                id="reasoning-1",
                session_id="session-1",
                message_id="assistant-2",
                text="thinking",
            ),
            ToolPart(
                id="tool-running-1",
                session_id="session-1",
                message_id="assistant-2",
                call_id="call-running-1",
                tool="bash",
                state=ToolStateRunning(
                    input={"cmd": "pytest"},
                    title="pytest -q",
                ),
            ),
            ToolPart(
                id="tool-done-1",
                session_id="session-1",
                message_id="assistant-2",
                call_id="call-done-1",
                tool="read",
                state=ToolStateCompleted(
                    input={"file_path": "app.py"},
                    output="line one\nline two",
                ),
            ),
        ],
    )
    user_message = MessageWithParts(
        info=UserMessage(
            id="user-2",
            session_id="session-1",
            time=TimeCreated(created=3),
            agent="we0",
            model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
            mode=AgentMode.TUI,
        ),
        parts=[
            TextPart(
                id="part-user-2",
                session_id="session-1",
                message_id="user-2",
                text="see image",
            ),
            FilePart(
                id="file-user-2",
                session_id="session-1",
                message_id="user-2",
                mime="image/png",
                filename="pasted-image-3.png",
                url="file:///tmp/pasted-image-3.png",
            ),
        ],
    )

    lines = RuntimeTranscriptMapper.from_messages([assistant_message, user_message])

    assert [line.text for line in lines] == [
        "thinking",
        "read(app.py)",
        "line one",
        "line two",
        "see image",
        "[Image #3]",
    ]
    assert [line.source for line in lines] == [
        "reasoning",
        "assistant",
        "tool",
        "tool",
        "user",
        "tool",
    ]
    assert all("pytest -q" not in line.text for line in lines)


def test_runtime_transcript_mapper_preserves_multiline_assistant_markdown() -> None:
    assistant_message = MessageWithParts(
        info=AssistantMessage(
            id="assistant-3",
            session_id="session-1",
            time=TimeCreatedCompleted(created=2),
            parent_id="user-1",
            model_id="gpt-5.4",
            provider_id="openai",
            agent="we0",
            path=MessagePath(cwd="/tmp", root="/tmp"),
            finish="stop",
        ),
        parts=[
            TextPart(
                id="part-assistant-3",
                session_id="session-1",
                message_id="assistant-3",
                text="# Title\n\n```python\nprint('hi')\n```",
            ),
        ],
    )

    lines = RuntimeTranscriptMapper.from_messages([assistant_message])

    assert len(lines) == 1
    assert lines[0].source == "assistant"
    assert lines[0].text == "# Title\n\n```python\nprint('hi')\n```"


def test_runtime_transcript_mapper_ignores_synthetic_user_text() -> None:
    message = MessageWithParts(
        info=UserMessage(
            id="user-1",
            session_id="session-1",
            time=TimeCreated(created=1),
            agent="we0",
            model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
            mode=AgentMode.TUI,
        ),
        parts=[
            TextPart(
                id="part-user-0",
                session_id="session-1",
                message_id="user-1",
                text="synthetic",
                synthetic=True,
            ),
            TextPart(
                id="part-user-1",
                session_id="session-1",
                message_id="user-1",
                text="visible",
            ),
        ],
    )

    lines = RuntimeTranscriptMapper.from_messages([message])

    assert [line.text for line in lines] == ["visible"]


@pytest.mark.asyncio
async def test_app_session_runtime_host_starts_without_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        AppSessionRuntimeHost,
        "_default_model_label",
        staticmethod(lambda: "openai/gpt-5.4"),
    )
    host = AppSessionRuntimeHost()

    assert await host.initialize() is None
    snapshot = await host.snapshot()

    assert snapshot.session_id is None
    assert snapshot.status_kind == "idle"


@pytest.mark.asyncio
async def test_app_session_runtime_host_create_and_switch_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = AppSessionRuntimeHost()

    created_row = SimpleNamespace(id="session-new", project_id="project-1")
    switched_row = SimpleNamespace(id="session-old", project_id="project-1")

    async def _fake_create() -> SimpleNamespace:
        return created_row

    async def _fake_get(session_id: str) -> SimpleNamespace | None:
        if session_id == "session-old":
            return switched_row
        return None

    async def _fake_resolve_model_label(_session_id: str) -> str:
        return "openai/gpt-5.4"

    monkeypatch.setattr("we0_agent.new_ui.app_runtime.Session.create", _fake_create)
    monkeypatch.setattr("we0_agent.new_ui.app_runtime.Session.get", _fake_get)
    monkeypatch.setattr(AppSessionRuntimeHost, "_resolve_model_label", staticmethod(_fake_resolve_model_label))
    monkeypatch.setattr(
        "we0_agent.new_ui.app_runtime.Instance.project",
        lambda: SimpleNamespace(id="project-1"),
    )

    created_id = await host.create_new_session()
    switched_id = await host.switch_session("session-old")

    assert created_id == "session-new"
    assert switched_id == "session-old"
    assert host.session_id == "session-old"


@pytest.mark.asyncio
async def test_app_session_runtime_host_snapshot_respects_revert_visibility(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = AppSessionRuntimeHost(session_id="session-1")
    stats = SimpleNamespace(message_count=1, message_updated_at=1, part_count=1, part_updated_at=1)

    messages = [
        MessageWithParts(
            info=UserMessage(
                id="user-1",
                session_id="session-1",
                time=TimeCreated(created=1),
                agent="we0",
                model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
                mode=AgentMode.TUI,
            ),
            parts=[
                TextPart(
                    id="part-user-1",
                    session_id="session-1",
                    message_id="user-1",
                    text="hello",
                )
            ],
        ),
        MessageWithParts(
            info=AssistantMessage(
                id="assistant-1",
                session_id="session-1",
                time=TimeCreatedCompleted(created=2),
                parent_id="user-1",
                model_id="gpt-5.4",
                provider_id="openai",
                agent="we0",
                path=MessagePath(cwd="/tmp", root="/tmp"),
                finish="stop",
            ),
            parts=[
                TextPart(
                    id="part-assistant-1",
                    session_id="session-1",
                    message_id="assistant-1",
                    text="reply",
                )
            ],
        ),
        MessageWithParts(
            info=UserMessage(
                id="user-2",
                session_id="session-1",
                time=TimeCreated(created=3),
                agent="we0",
                model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
                mode=AgentMode.TUI,
            ),
            parts=[
                TextPart(
                    id="part-user-2",
                    session_id="session-1",
                    message_id="user-2",
                    text="hidden",
                )
            ],
        ),
    ]

    async def _fake_get(session_id: str) -> SimpleNamespace | None:
        if session_id != "session-1":
            return None
        return SimpleNamespace(id="session-1", project_id="project-1")

    async def _fake_history_stats(_session_id: str):
        return stats

    async def _fake_stream_messages(_session_id: str):
        return messages

    async def _fake_resolve_model_label(_session_id: str) -> str:
        return "openai/gpt-5.4"

    monkeypatch.setattr("we0_agent.new_ui.app_runtime.Session.get", _fake_get)
    monkeypatch.setattr("we0_agent.new_ui.app_runtime.Session.history_stats", _fake_history_stats)
    monkeypatch.setattr("we0_agent.new_ui.app_runtime.Session.stream_messages", _fake_stream_messages)
    monkeypatch.setattr(
        "we0_agent.new_ui.app_runtime.SessionStatus.get",
        staticmethod(lambda _session_id: SimpleNamespace(type="idle")),
    )
    monkeypatch.setattr(
        "we0_agent.new_ui.app_runtime.Session.from_row",
        staticmethod(lambda _row: SimpleNamespace(revert=SessionRevert(message_id="user-2"))),
    )
    monkeypatch.setattr(
        AppSessionRuntimeHost,
        "_resolve_model_label",
        staticmethod(_fake_resolve_model_label),
    )
    monkeypatch.setattr(
        "we0_agent.new_ui.app_runtime.Instance.project",
        lambda: SimpleNamespace(id="project-1"),
    )

    snapshot = await host.snapshot()

    assert [line.text for line in snapshot.transcript] == ["hello", "reply"]

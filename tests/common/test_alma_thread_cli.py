from __future__ import annotations

import asyncio
from types import SimpleNamespace

import click
from click.testing import CliRunner

from we0_agent.__main__ import AlmaCliRuntime, cli
from we0_agent.core.session.message import (
    AssistantMessage,
    MessageModel,
    MessagePath,
    TextPart,
    TimeCreated,
    TimeCreatedCompleted,
    UserMessage,
)
from we0_agent.core.session.session import MessageWithParts, Session


def test_thread_messages_cli_renders_recent_visible_turns(
    monkeypatch,
) -> None:
    def _invoke_project(project_dir, handler, *, ensure_config=True):  # noqa: ANN001, ARG001
        result = asyncio.run(handler())
        if result is not None:
            click.echo(result)

    async def _get(session_id: str):
        return SimpleNamespace(id=session_id, title="Parent Chat", parent_id="root-session")

    async def _stream_messages(session_id: str):
        return [
            MessageWithParts(
                info=UserMessage(
                    id="user-1",
                    session_id=session_id,
                    time=TimeCreated(created=0),
                    agent="build",
                    model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
                ),
                parts=[
                    TextPart(
                        id="part-1",
                        session_id=session_id,
                        message_id="user-1",
                        text="<system-reminder>ignore me</system-reminder>",
                        synthetic=True,
                    ),
                    TextPart(
                        id="part-2",
                        session_id=session_id,
                        message_id="user-1",
                        text="hello from parent thread",
                    ),
                ],
            ),
            MessageWithParts(
                info=AssistantMessage(
                    id="assistant-1",
                    session_id=session_id,
                    time=TimeCreatedCompleted(created=1),
                    parent_id="user-1",
                    model_id="gpt-5.4",
                    provider_id="openai",
                    agent="build",
                    path=MessagePath(cwd="/tmp", root="/tmp"),
                ),
                parts=[
                    TextPart(
                        id="part-3",
                        session_id=session_id,
                        message_id="assistant-1",
                        text="hey, I remember this context",
                    )
                ],
            ),
        ]

    monkeypatch.setattr(AlmaCliRuntime, "invoke_project", _invoke_project)
    monkeypatch.setattr(Session, "get", _get)
    monkeypatch.setattr(Session, "stream_messages", _stream_messages)

    runner = CliRunner()
    result = runner.invoke(cli, ["thread", "messages", "parent-session-1", "--limit", "5"])

    assert result.exit_code == 0
    assert "thread_id=parent-session-1" in result.output
    assert "title=Parent Chat" in result.output
    assert "[1] user: hello from parent thread" in result.output
    assert "[2] assistant: hey, I remember this context" in result.output
    assert "ignore me" not in result.output

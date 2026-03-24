from __future__ import annotations

import pytest

from we0_agent.core.background.notification import NotificationManager, TaskNotification
from we0_agent.core.session.message import MessageModel, TextPart


@pytest.mark.asyncio
async def test_notification_idle_injection_marks_part_as_notification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded_parts: list[TextPart] = []
    loop_calls: list[object] = []

    async def _fake_get_last_model(_session_id: str) -> MessageModel:
        return MessageModel(provider_id="openai", model_id="gpt-test")

    async def _fake_default_agent() -> str:
        return "default"

    async def _fake_update_message(_info: object) -> None:
        return None

    async def _fake_update_part(part: TextPart) -> None:
        recorded_parts.append(part)

    async def _fake_loop(loop_input: object) -> None:
        loop_calls.append(loop_input)

    monkeypatch.setattr("we0_agent.core.background.notification.Session.get_last_model", _fake_get_last_model)
    monkeypatch.setattr("we0_agent.core.background.notification._Agent.default_agent", _fake_default_agent)
    monkeypatch.setattr("we0_agent.core.background.notification.Session.update_message", _fake_update_message)
    monkeypatch.setattr("we0_agent.core.background.notification.Session.update_part", _fake_update_part)
    monkeypatch.setattr(
        "we0_agent.core.session.prompt.SessionPrompt.loop",
        _fake_loop,
    )

    await NotificationManager.inject_as_user_message(
        "session-1",
        TaskNotification(
            task_id="task-1",
            task_type="background_agent",
            description="Run tests",
            status="completed",
            result="All green",
        ),
    )

    assert len(recorded_parts) == 1
    assert recorded_parts[0].metadata == {
        "source": "notification",
        "task_id": "task-1",
        "task_type": "background_agent",
        "status": "completed",
    }
    assert loop_calls

from __future__ import annotations

from we0_agent.core.session.helper.loop_helper import build_user_model_content
from we0_agent.core.session.message import TextPart


def test_build_user_model_content_places_synthetic_blocks_before_user_blocks() -> None:
    content = build_user_model_content([
        TextPart(id="p1", session_id="session-1", message_id="m1", text="你有什么工具呢"),
        TextPart(
            id="p2",
            session_id="session-1",
            message_id="m1",
            text="<system-reminder>\nThe following skills are available...\n</system-reminder>",
            synthetic=True,
        ),
        TextPart(
            id="p3",
            session_id="session-1",
            message_id="m1",
            text="<available-deferred-tools>\nRead\nWrite\n</available-deferred-tools>",
            synthetic=True,
        ),
    ])

    assert content == [
        {"type": "text", "text": "<system-reminder>\nThe following skills are available...\n</system-reminder>"},
        {"type": "text", "text": "<available-deferred-tools>\nRead\nWrite\n</available-deferred-tools>"},
        {"type": "text", "text": "你有什么工具呢"},
    ]

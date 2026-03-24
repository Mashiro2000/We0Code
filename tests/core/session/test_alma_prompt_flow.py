import pytest

from we0_agent.core.session.helper.loop_helper import build_user_model_content
from we0_agent.core.session.message import (
    AssistantMessage,
    MessageModel,
    MessagePath,
    TextPart,
    TimeCreated,
    TimeCreatedCompleted,
    TimeRangeCompacted,
    ToolPart,
    ToolStateCompleted,
    UserMessage,
)
from we0_agent.core.session.prompt import (
    _build_memory_extraction_messages,
    _extract_memories_safe,
    _build_memory_cleanup_context,
    _collect_message_used_memories,
    _collect_used_memories,
)
from we0_agent.core.session.session import MessageWithParts


def test_build_user_model_content_prioritizes_semantic_memory_then_context() -> None:
    parts = [
        TextPart(
            id="part-1",
            session_id="session-1",
            message_id="message-1",
            text="real user text",
        ),
        TextPart(
            id="part-2",
            session_id="session-1",
            message_id="message-1",
            text="<system-reminder>agent</system-reminder>",
            synthetic=True,
            metadata={"source": "agent_md"},
        ),
        TextPart(
            id="part-3",
            session_id="session-1",
            message_id="message-1",
            text="semantic memory block",
            synthetic=True,
            metadata={"source": "semantic_memory"},
        ),
        TextPart(
            id="part-4",
            session_id="session-1",
            message_id="message-1",
            text="[Context: datetime + emotion]",
            synthetic=True,
            metadata={"source": "context_reminder"},
        ),
    ]

    content = build_user_model_content(parts)

    assert isinstance(content, list)
    assert [block["text"] for block in content] == [
        "semantic memory block",
        "[Context: datetime + emotion]",
        "<system-reminder>agent</system-reminder>",
        "real user text",
    ]


def test_memory_extraction_messages_keep_group_sender_and_drop_synthetic_reminders() -> None:
    user_message = MessageWithParts(
        info=UserMessage(
            id="user-1",
            session_id="session-1",
            time=TimeCreated(created=0),
            agent="build",
            model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
        ),
        parts=[
            TextPart(
                id="part-1",
                session_id="session-1",
                message_id="user-1",
                text="[IM Context]\nPlatform: telegram\nSender Name: Alice",
                synthetic=True,
            ),
            TextPart(
                id="part-2",
                session_id="session-1",
                message_id="user-1",
                text="<system-reminder>persistent skill reminder</system-reminder>",
                synthetic=True,
            ),
            TextPart(
                id="part-3",
                session_id="session-1",
                message_id="user-1",
                text="hello there",
            ),
        ],
    )
    assistant_message = MessageWithParts(
        info=AssistantMessage(
            id="assistant-1",
            session_id="session-1",
            time=TimeCreatedCompleted(created=0),
            parent_id="user-1",
            model_id="gpt-5.4",
            provider_id="openai",
            agent="build",
            path=MessagePath(cwd="/tmp", root="/tmp"),
        ),
        parts=[
            TextPart(
                id="part-4",
                session_id="session-1",
                message_id="assistant-1",
                text="hi Alice",
            )
        ],
    )

    messages = _build_memory_extraction_messages([user_message, assistant_message], is_group=True)

    assert messages == [
        {"role": "user", "content": "[From: Alice] hello there"},
        {"role": "assistant", "content": "hi Alice"},
    ]


def test_memory_extraction_messages_fallback_to_sender_username_for_group_attribution() -> None:
    user_message = MessageWithParts(
        info=UserMessage(
            id="user-2",
            session_id="session-1",
            time=TimeCreated(created=0),
            agent="build",
            model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
        ),
        parts=[
            TextPart(
                id="part-1",
                session_id="session-1",
                message_id="user-2",
                text="[IM Context]\nPlatform: telegram\nSender Username: @alice_dev",
                synthetic=True,
            ),
            TextPart(
                id="part-2",
                session_id="session-1",
                message_id="user-2",
                text="hello again",
            ),
        ],
    )

    messages = _build_memory_extraction_messages([user_message], is_group=True)

    assert messages == [
        {"role": "user", "content": "[From: @alice_dev] hello again"},
    ]


def test_collect_used_memories_reads_recall_tool_outputs() -> None:
    parts = [
        ToolPart(
            id="tool-1",
            session_id="session-1",
            message_id="assistant-1",
            call_id="call-1",
            tool="Recall",
            state=ToolStateCompleted(
                input={"query": "preferences"},
                output="Found memories",
                title="Recall",
                metadata={
                    "memories": [
                        {"id": "mem-1", "content": "User prefers Python"},
                        {"id": "mem-1", "content": "User prefers Python"},
                    ]
                },
                time=TimeRangeCompacted(start=0, end=1),
            ),
        ),
        ToolPart(
            id="tool-2",
            session_id="session-1",
            message_id="assistant-1",
            call_id="call-2",
            tool="WebSearch",
            state=ToolStateCompleted(
                input={"query": "python"},
                output="irrelevant",
                title="WebSearch",
                metadata={},
                time=TimeRangeCompacted(start=0, end=1),
            ),
        ),
    ]

    used_memories = _collect_used_memories(parts)

    assert used_memories == [
        {"id": "mem-1", "content": "User prefers Python", "type": "used"}
    ]


def test_collect_used_memories_reads_semantic_memory_metadata() -> None:
    parts = [
        TextPart(
            id="text-1",
            session_id="session-1",
            message_id="user-1",
            text="## Relevant Memories\n1. User likes tea",
            synthetic=True,
            metadata={
                "source": "semantic_memory",
                "memories": [
                    {"id": "mem-2", "content": "User likes tea"},
                    {"id": "mem-2", "content": "User likes tea"},
                ],
            },
        ),
    ]

    used_memories = _collect_used_memories(parts)

    assert used_memories == [
        {"id": "mem-2", "content": "User likes tea", "type": "used"}
    ]


def test_collect_message_used_memories_merges_parent_semantic_memory_and_recall() -> None:
    user_message = MessageWithParts(
        info=UserMessage(
            id="user-1",
            session_id="session-1",
            time=TimeCreated(created=0),
            agent="build",
            model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
        ),
        parts=[
            TextPart(
                id="text-1",
                session_id="session-1",
                message_id="user-1",
                text="## Relevant Memories\n1. User likes tea",
                synthetic=True,
                metadata={
                    "source": "semantic_memory",
                    "memories": [
                        {"id": "mem-2", "content": "User likes tea"},
                    ],
                },
            ),
            TextPart(
                id="text-2",
                session_id="session-1",
                message_id="user-1",
                text="What do I like?",
            ),
        ],
    )
    assistant_message = MessageWithParts(
        info=AssistantMessage(
            id="assistant-1",
            session_id="session-1",
            time=TimeCreatedCompleted(created=0),
            parent_id="user-1",
            model_id="gpt-5.4",
            provider_id="openai",
            agent="build",
            path=MessagePath(cwd="/tmp", root="/tmp"),
        ),
        parts=[
            ToolPart(
                id="tool-1",
                session_id="session-1",
                message_id="assistant-1",
                call_id="call-1",
                tool="Recall",
                state=ToolStateCompleted(
                    input={"query": "preferences"},
                    output="Found memories",
                    title="Recall",
                    metadata={
                        "memories": [
                            {"id": "mem-3", "content": "User prefers concise replies"},
                        ]
                    },
                    time=TimeRangeCompacted(start=0, end=1),
                ),
            ),
        ],
    )

    used_memories = _collect_message_used_memories(
        [user_message, assistant_message],
        assistant_message,
    )

    assert used_memories == [
        {"id": "mem-2", "content": "User likes tea", "type": "used"},
        {"id": "mem-3", "content": "User prefers concise replies", "type": "used"},
    ]


def test_build_memory_cleanup_context_serializes_recent_conversation() -> None:
    context = _build_memory_cleanup_context([
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "second"},
        {"role": "user", "content": ""},
    ])

    assert context == "user: first\n\nassistant: second"


@pytest.mark.asyncio
async def test_extract_memories_safe_merges_cleanup_deleted_memories(monkeypatch) -> None:
    user_message = MessageWithParts(
        info=UserMessage(
            id="user-1",
            session_id="session-1",
            time=TimeCreated(created=0),
            agent="build",
            model=MessageModel(provider_id="openai", model_id="gpt-5.4"),
        ),
        parts=[
            TextPart(
                id="user-text-1",
                session_id="session-1",
                message_id="user-1",
                text="I no longer need the interview prep reminder",
            ),
        ],
    )
    assistant = AssistantMessage(
        id="assistant-1",
        session_id="session-1",
        time=TimeCreatedCompleted(created=0),
        parent_id="user-1",
        model_id="gpt-5.4",
        provider_id="openai",
        agent="build",
        path=MessagePath(cwd="/tmp", root="/tmp"),
    )
    assistant_message = MessageWithParts(
        info=assistant,
        parts=[
            TextPart(
                id="assistant-text-1",
                session_id="session-1",
                message_id="assistant-1",
                text="okay, I'll stop using that old reminder",
            ),
        ],
    )

    updated_messages: list[AssistantMessage] = []

    async def _session_get(_session_id: str):
        return type("Row", (), {"is_incognito": False})()

    async def _stream_messages(_session_id: str):
        return [user_message, assistant_message]

    async def _update_message(message):
        updated_messages.append(message)

    async def _extract_detailed(messages, **kwargs):
        assert messages == [
            {"role": "user", "content": "I no longer need the interview prep reminder"},
            {"role": "assistant", "content": "okay, I'll stop using that old reminder"},
        ]
        return type("Result", (), {
            "created": [],
            "deleted": [
                type("Record", (), {"id": "mem-extract", "content": "Old interview reminder"})(),
            ],
        })()

    async def _cleanup_detailed(*, context: str, user_id: str | None = None, **kwargs):
        assert context == (
            "user: I no longer need the interview prep reminder\n\n"
            "assistant: okay, I'll stop using that old reminder"
        )
        assert user_id == "telegram:42"
        from we0_agent.core.memory.cleanup import MemoryCleanupRecord, MemoryCleanupResult

        return MemoryCleanupResult(
            deleted=[
                MemoryCleanupRecord(id="mem-cleanup", content="Interview is tomorrow"),
            ]
        )

    monkeypatch.setattr("we0_agent.core.session.prompt.Session.get", _session_get)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.stream_messages", _stream_messages)
    monkeypatch.setattr("we0_agent.core.session.prompt.Session.update_message", _update_message)
    monkeypatch.setattr(
        "we0_agent.core.session.prompt.MemoryExtraction.extract_detailed",
        _extract_detailed,
    )
    monkeypatch.setattr(
        "we0_agent.core.session.prompt.MemoryCleanup.run_detailed",
        _cleanup_detailed,
    )

    await _extract_memories_safe("session-1", user_id="telegram:42")

    assert len(updated_messages) == 1
    metadata = updated_messages[0].metadata
    assert metadata is not None
    assert metadata["memoryExtracted"] is True
    assert [item["id"] for item in metadata["deletedMemories"]] == [
        "mem-extract",
        "mem-cleanup",
    ]

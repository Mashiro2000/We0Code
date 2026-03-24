from we0_agent.core.session.helper.loop_helper import (
    build_user_model_content,
    messages_to_model,
)
from we0_agent.core.session.message import (
    AssistantMessage,
    FilePart,
    MessagePath,
    MessageModel,
    Part,
    TextPart,
    TimeCreatedCompleted,
    TimeRangeCompacted,
    ToolPart,
    ToolStateCompleted,
    TimeCreated,
    UserMessage,
)
from we0_agent.core.session.session import MessageWithParts


def test_build_user_model_content_includes_image_blocks() -> None:
    parts = [
        TextPart(id="p1", session_id="s1", message_id="u1", text="Describe this image"),
        FilePart(
            id="p2",
            session_id="s1",
            message_id="u1",
            mime="image/png",
            filename="pasted-image-1.png",
            url="data:image/png;base64,Zm9v",
        ),
    ]

    content = build_user_model_content(parts)

    assert content == [
        {"type": "text", "text": "Describe this image"},
        {
            "type": "image_url",
            "image_url": {
                "url": "data:image/png;base64,Zm9v",
            },
        },
    ]


def test_messages_to_model_preserves_image_only_user_messages() -> None:
    user_message = UserMessage(
        id="u1",
        session_id="s1",
        time=TimeCreated(created=1),
        agent="main",
        model=MessageModel(provider_id="anthropic-like", model_id="claude-sonnet-4-6"),
    )
    parts: list[Part] = [
        FilePart(
            id="p1",
            session_id="s1",
            message_id="u1",
            mime="image/jpeg",
            filename="dragged-photo.jpg",
            url="data:image/jpeg;base64,Zm9v",
        )
    ]

    messages = messages_to_model([MessageWithParts(info=user_message, parts=parts)])

    assert messages == [
        {
            "role": "user",
            "content": [
                {
                    "type": "image_url",
                    "image_url": {
                        "url": "data:image/jpeg;base64,Zm9v",
                    },
                }
            ],
        }
    ]


def test_build_user_model_content_ignores_unsupported_image_mime() -> None:
    parts = [
        FilePart(
            id="p1",
            session_id="s1",
            message_id="u1",
            mime="image/bmp",
            filename="clip.bmp",
            url="data:image/bmp;base64,Zm9v",
        )
    ]

    content = build_user_model_content(parts)

    assert content is None


def test_messages_to_model_can_strip_tool_references_for_compaction() -> None:
    assistant_message = AssistantMessage(
        id="a1",
        session_id="s1",
        parent_id="u1",
        provider_id="anthropic-like",
        model_id="claude-sonnet-4-6",
        agent="build",
        path=MessagePath(cwd="/tmp", root="/tmp"),
        time=TimeCreatedCompleted(created=1),
        cost=0.0,
    )
    tool_part = ToolPart(
        id="p1",
        session_id="s1",
        message_id="a1",
        call_id="call_1",
        tool="ToolSearch",
        state=ToolStateCompleted(
            input={"query": "select:Read"},
            output="Fetched deferred tool schema.",
            metadata={"tool_references": ["Read", "Edit"]},
            time=TimeRangeCompacted(start=1, end=2),
        ),
    )

    messages = messages_to_model(
        [MessageWithParts(info=assistant_message, parts=[tool_part])],
        include_tool_references=False,
    )

    assert messages == [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "ToolSearch",
                        "arguments": '{"query": "select:Read"}',
                    },
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call_1",
            "content": "Activated deferred tools: Read, Edit\n\nFetched deferred tool schema.",
        },
    ]


def test_messages_to_model_groups_old_assistant_reply_before_newer_user() -> None:
    model = MessageModel(provider_id="anthropic-like", model_id="claude-sonnet-4-6")
    old_user = UserMessage(
        id="u1",
        session_id="s1",
        time=TimeCreated(created=1),
        agent="build",
        model=model,
    )
    tool_call_assistant = AssistantMessage(
        id="a1",
        session_id="s1",
        parent_id="u1",
        provider_id="anthropic-like",
        model_id="claude-sonnet-4-6",
        agent="build",
        path=MessagePath(cwd="/tmp", root="/tmp"),
        time=TimeCreatedCompleted(created=2),
        cost=0.0,
    )
    newer_user = UserMessage(
        id="u2",
        session_id="s1",
        time=TimeCreated(created=3),
        agent="build",
        model=model,
    )
    late_old_reply = AssistantMessage(
        id="a2",
        session_id="s1",
        parent_id="u1",
        provider_id="anthropic-like",
        model_id="claude-sonnet-4-6",
        agent="build",
        path=MessagePath(cwd="/tmp", root="/tmp"),
        time=TimeCreatedCompleted(created=4, completed=5),
        cost=0.0,
        finish="stop",
    )

    messages = messages_to_model([
        MessageWithParts(
            info=old_user,
            parts=[TextPart(id="p1", session_id="s1", message_id="u1", text="send a message")],
        ),
        MessageWithParts(
            info=tool_call_assistant,
            parts=[
                ToolPart(
                    id="p2",
                    session_id="s1",
                    message_id="a1",
                    call_id="call_1",
                    tool="SendMessage",
                    state=ToolStateCompleted(
                        input={"to": "team-lead", "text": "hi"},
                        output='{"success": true}',
                        time=TimeRangeCompacted(start=2, end=3),
                    ),
                )
            ],
        ),
        MessageWithParts(
            info=newer_user,
            parts=[TextPart(id="p3", session_id="s1", message_id="u2", text="lead replied")],
        ),
        MessageWithParts(
            info=late_old_reply,
            parts=[TextPart(id="p4", session_id="s1", message_id="a2", text="hello from buddy")],
        ),
    ])

    assert [message["role"] for message in messages] == [
        "user",
        "assistant",
        "tool",
        "assistant",
        "user",
    ]
    assert messages[-1] == {"role": "user", "content": "lead replied"}

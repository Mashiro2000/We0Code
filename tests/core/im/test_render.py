from we0_agent.common.domain.entities.permission import PermissionAskedPayload
from we0_agent.core.im.render import (
    build_im_context_text,
    build_permission_actions,
    format_permission_prompt,
    parse_permission_reply,
)


def test_build_im_context_text_exposes_message_tag_for_telegram_links() -> None:
    context = build_im_context_text(
        platform="telegram",
        chat_id="-1001886218691",
        thread_id=None,
        sender_id="42",
        sender_name="Alice",
        sender_username="alice",
        message_id="396599",
        chat_type="supergroup",
        mentions_bot=True,
        reply_to_bot=False,
        command_name="help",
        sticker_emoji="😂",
        attachment_count=2,
    )

    assert "Chat ID: -1001886218691" in context
    assert "Chat Type: supergroup" in context
    assert "Conversation Style: group" in context
    assert "Sender Username: @alice" in context
    assert "Bot Mentioned: yes" in context
    assert "Replying To You: no" in context
    assert "Telegram Command: help" in context
    assert "Sticker Emoji: 😂" in context
    assert "Attachment Count: 2" in context
    assert "Message ID: 396599" in context
    assert "Message Tag: [msg:396599]" in context


def test_permission_rendering_explains_project_persistence() -> None:
    payload = PermissionAskedPayload(
        id="permission-1",
        session_id="session-1",
        permission="bash",
        patterns=["pytest"],
    )

    prompt = format_permission_prompt(payload)
    actions = build_permission_actions(payload)

    assert "永久允许（当前项目）" in prompt
    assert "always (persist for this project)" in prompt
    assert [action.label for action in actions] == [
        "Allow once",
        "Always allow in this project",
        "Reject",
    ]


def test_parse_permission_reply_accepts_project_scoped_always_alias() -> None:
    assert parse_permission_reply("本项目总是允许 继续执行") == ("always", "继续执行")

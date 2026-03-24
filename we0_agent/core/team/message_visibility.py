from __future__ import annotations

from collections.abc import Collection, Iterable

from we0_agent.core.session.message import AssistantMessage, TextPart, UserMessage
from we0_agent.core.session.session import MessageWithParts


class TeamMessageVisibility:
    @staticmethod
    def is_team_message_part(part: object) -> bool:
        return (
                isinstance(part, TextPart)
                and part.synthetic is True
                and not part.ignored
                and bool(part.text.strip())
                and isinstance(part.metadata, dict)
                and part.metadata.get("source") == "team_message"
        )

    @staticmethod
    def is_team_message_turn(message: MessageWithParts) -> bool:
        info = message.info
        if isinstance(info, UserMessage) and info.variant == "team_message":
            return True
        return any(
            TeamMessageVisibility.is_team_message_part(part)
            for part in message.parts
        )

    @staticmethod
    def collect_turn_ids(messages: Iterable[MessageWithParts]) -> set[str]:
        return {
            message.info.id
            for message in messages
            if TeamMessageVisibility.is_team_message_turn(message)
        }

    @staticmethod
    def is_team_message_reply(
            message: MessageWithParts,
            team_message_turn_ids: Collection[str],
    ) -> bool:
        return (
                isinstance(message.info, AssistantMessage)
                and message.info.parent_id in team_message_turn_ids
        )

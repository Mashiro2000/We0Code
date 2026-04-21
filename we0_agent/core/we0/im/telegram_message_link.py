from __future__ import annotations


class TelegramMessageLinkService:
    """Format Telegram message links for public and private groups."""

    @staticmethod
    def format_message_link(
            *,
            chat_id: str,
            message_id: str,
            public_username: str | None = None,
    ) -> str:
        normalized_username = str(public_username or "").strip().lstrip("@")
        normalized_message_id = str(message_id).strip()
        if not normalized_message_id:
            raise ValueError("Telegram message_id is required to generate a message link.")

        if normalized_username:
            return f"https://t.me/{normalized_username}/{int(normalized_message_id)}"

        normalized_chat_id = str(chat_id).strip()
        if normalized_chat_id.startswith("-100") and normalized_chat_id[4:].isdigit():
            return f"https://t.me/c/{normalized_chat_id[4:]}/{int(normalized_message_id)}"
        if normalized_chat_id.startswith("-") and normalized_chat_id[1:].isdigit():
            return f"https://t.me/c/{normalized_chat_id[1:]}/{int(normalized_message_id)}"

        raise ValueError(
            "Telegram message link generation currently supports group/supergroup chat IDs. "
            "Pass a public username when needed."
        )

    @classmethod
    def maybe_format_message_link(
            cls,
            *,
            chat_id: str,
            message_id: str | None,
            public_username: str | None = None,
    ) -> str | None:
        normalized_message_id = str(message_id or "").strip()
        if not normalized_message_id:
            return None
        try:
            return cls.format_message_link(
                chat_id=chat_id,
                message_id=normalized_message_id,
                public_username=public_username,
            )
        except (TypeError, ValueError):
            return None

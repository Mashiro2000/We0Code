from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict

from we0_agent.common.constants.constants import Constants
from we0_agent.core.we0.storage.user_profile_storage import UserProfileStorage


class SelfieAlbumAccessError(PermissionError):
    """Raised when a selfie album file is sent outside the owner private chat."""


class SelfieAlbumChatPolicy(BaseModel):
    model_config = ConfigDict()

    chat_id: str
    owner_telegram_id: str | None = None

    @property
    def is_group_chat(self) -> bool:
        return self.chat_id.startswith("-")

    @property
    def is_owner_private_chat(self) -> bool:
        return (
            not self.is_group_chat
            and bool(self.owner_telegram_id)
            and self.chat_id == self.owner_telegram_id
        )


class SelfieAlbumPolicy:
    """Official selfie album privacy enforcement for outbound Telegram sends."""

    @staticmethod
    def album_root() -> Path:
        return Path(Constants.PathConstants.we0_selfies_path).expanduser().resolve()

    @classmethod
    def is_album_path(cls, path: Path) -> bool:
        try:
            path.expanduser().resolve().relative_to(cls.album_root())
        except ValueError:
            return False
        return True

    @classmethod
    async def assert_telegram_attachment_allowed(
        cls,
        *,
        chat_id: str,
        attachment_path: Path,
    ) -> None:
        if not cls.is_album_path(attachment_path):
            return

        policy = await cls._telegram_chat_policy(chat_id)
        if policy.is_owner_private_chat:
            return

        if not policy.owner_telegram_id:
            raise SelfieAlbumAccessError(
                "selfie album files are private and can only be sent to the verified owner private chat; "
                "configure telegram_id in USER.md first"
            )

        raise SelfieAlbumAccessError(
            "selfie album files are private and can only be sent in the owner private chat"
        )

    @staticmethod
    async def _telegram_chat_policy(chat_id: str) -> SelfieAlbumChatPolicy:
        profile = await UserProfileStorage.read()
        owner_telegram_id = profile.frontmatter.get("telegram_id", "").strip() or None
        return SelfieAlbumChatPolicy(
            chat_id=str(chat_id).strip(),
            owner_telegram_id=owner_telegram_id,
        )

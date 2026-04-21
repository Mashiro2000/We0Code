from __future__ import annotations

from pydantic import BaseModel, ConfigDict, ValidationError

from we0_agent.core.we0.im.models import IMConversationRef
from we0_agent.core.we0.im.telegram_message_link import TelegramMessageLinkService
from we0_agent.core.we0.im.telegram_actions import TelegramNativeControl
from we0_agent.core.we0.storage.chat_log_storage import ChatLogStorage
from we0_agent.core.we0.storage.user_profile_storage import UserProfileStorage


class OwnerTelegramTarget(BaseModel):
    model_config = ConfigDict()

    owner_reference: str
    telegram_user_id: str | None = None

    @property
    def is_configured(self) -> bool:
        return bool(self.telegram_user_id)

    def dm_command(self) -> str:
        if not self.telegram_user_id:
            return 'we0 dm <userId> "message"'
        return f'we0 dm {self.telegram_user_id} "message"'


class TelegramGroupMessageRef(BaseModel):
    model_config = ConfigDict()

    chat_id: str
    message_id: str
    public_username: str | None = None

    @classmethod
    def from_inbound_message(
            cls,
            *,
            chat_id: str,
            message_id: str | None,
            raw_update: object,
    ) -> "TelegramGroupMessageRef | None":
        normalized_message_id = str(message_id or "").strip()
        if not normalized_message_id:
            return None

        return cls(
            chat_id=chat_id,
            message_id=normalized_message_id,
            public_username=TelegramInboundUpdateParser.maybe_public_username(raw_update),
        )

    def message_link(self) -> str | None:
        return TelegramMessageLinkService.maybe_format_message_link(
            chat_id=self.chat_id,
            message_id=self.message_id,
            public_username=self.public_username,
        )


class OwnerTelegramReport(BaseModel):
    model_config = ConfigDict()

    summary: str
    group_message: TelegramGroupMessageRef | None = None

    def render(self) -> str:
        normalized = OwnerReportService.normalize_summary(self.summary)
        lines = [normalized]
        if self.group_message is not None:
            link = self.group_message.message_link()
            if link:
                lines.append(f"Message link: {link}")
        return "\n".join(lines)


class _TelegramInboundChatSnapshot(BaseModel):
    username: str | None = None


class _TelegramInboundMessageSnapshot(BaseModel):
    chat: _TelegramInboundChatSnapshot | None = None


class _TelegramInboundUpdateSnapshot(BaseModel):
    message: _TelegramInboundMessageSnapshot | None = None


class TelegramInboundUpdateParser:
    """Small typed parser for the Telegram raw update boundary."""

    @staticmethod
    def maybe_public_username(raw_update: object) -> str | None:
        if not isinstance(raw_update, dict):
            return None
        try:
            snapshot = _TelegramInboundUpdateSnapshot.model_validate(raw_update)
        except ValidationError:
            return None
        return str(snapshot.message and snapshot.message.chat and snapshot.message.chat.username or "").strip() or None


class OwnerReportService:
    """Resolve and use the owner's Telegram DM target."""

    @staticmethod
    async def resolve_telegram_target() -> OwnerTelegramTarget:
        profile = await UserProfileStorage.read()
        return OwnerTelegramTarget(
            owner_reference=profile.owner_reference_text(),
            telegram_user_id=profile.frontmatter.get("telegram_id", "").strip() or None,
        )

    @classmethod
    async def send_telegram_report(
            cls,
            summary: str,
            *,
            project_root: str | None = None,
            group_message: TelegramGroupMessageRef | None = None,
    ) -> None:
        target = await cls.resolve_telegram_target()
        if not target.telegram_user_id:
            raise RuntimeError("telegram_id is not configured in USER.md")

        rendered = OwnerTelegramReport(
            summary=summary,
            group_message=group_message,
        ).render()
        if not rendered:
            raise RuntimeError("owner report summary cannot be empty")

        await TelegramNativeControl.send_message_from_settings(
            chat_id=target.telegram_user_id,
            text=rendered,
            project_root=project_root,
        )
        await ChatLogStorage.record_outbound(
            IMConversationRef(platform="telegram", chat_id=target.telegram_user_id),
            rendered,
        )

    @staticmethod
    def normalize_summary(summary: str) -> str:
        return " ".join(summary.split()).strip()

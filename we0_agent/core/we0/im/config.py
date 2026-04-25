from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, SecretStr

from we0_agent.common.constants.constants import Constants

class TelegramTtsConfig(BaseModel):
    """Telegram auto voice-reply settings."""

    auto: Literal["off", "inbound", "smart", "always"] = "inbound"


class IMChannelConfig(BaseModel):
    """Base Pydantic config for one IM adapter."""

    platform: str
    enabled: bool = True


class TelegramPollingConfig(BaseModel):
    """Long-polling knobs for Telegram Bot API."""

    timeout_seconds: int = Field(default=25, ge=1, le=50)
    reconnect_delay_seconds: float = Field(default=2.0, ge=0.1, le=60.0)


class TelegramIMConfig(IMChannelConfig):
    """Telegram adapter config."""

    platform: Literal["telegram"] = "telegram"
    bot_token: SecretStr
    use_profile_access: bool = False
    api_base: str = "https://api.telegram.org"
    trust_env: bool = True
    proxy_url: str = ""
    allowed_chat_ids: list[str] = Field(default_factory=list)
    allowed_user_ids: list[str] = Field(default_factory=list)
    require_mention_in_groups: bool = False
    allow_group_replies: bool = True
    register_commands: bool = True
    drop_pending_updates: bool = False
    download_attachments: bool = True
    media_dir: str = Field(
        default_factory=lambda: Constants.PathConstants.we0_telegram_media_path
    )
    polling: TelegramPollingConfig = Field(default_factory=TelegramPollingConfig)
    tts: TelegramTtsConfig = Field(default_factory=TelegramTtsConfig)


class IMRoutingConfig(BaseModel):
    """Generic IM routing policy."""

    auto_create_session: bool = True
    title_mode: Literal["sender_preview", "sender", "platform"] = "sender_preview"
    fallback_title: str = "IM conversation"
    restrict_group_interactions_to_requester: bool = True
    telegram_group_prompt_entry: bool = True
    pending_timeout_seconds: float = Field(default=300.0, ge=0.1, le=86400.0)

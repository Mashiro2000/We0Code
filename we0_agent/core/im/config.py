from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, SecretStr

from we0_agent.common.constants.constants import Constants
from we0_agent.core.path_resolver.project_paths import ProjectPathResolver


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
    api_base: str = "https://api.telegram.org"
    trust_env: bool = True
    proxy_url: str = ""
    allowed_chat_ids: list[str] = Field(default_factory=list)
    allowed_user_ids: list[str] = Field(default_factory=list)
    require_mention_in_groups: bool = True
    allow_group_replies: bool = True
    register_commands: bool = True
    drop_pending_updates: bool = False
    download_attachments: bool = True
    media_dir: str = Field(
        default_factory=lambda: str(ProjectPathResolver.telegram_media_dir(Constants.PathConstants.We0clawDir))
    )
    polling: TelegramPollingConfig = Field(default_factory=TelegramPollingConfig)


class IMRoutingConfig(BaseModel):
    """Generic IM routing policy."""

    auto_create_session: bool = True
    title_mode: Literal["sender_preview", "sender", "platform"] = "sender_preview"
    fallback_title: str = "IM conversation"
    restrict_group_interactions_to_requester: bool = True
    pending_timeout_seconds: float = Field(default=300.0, ge=0.1, le=86400.0)


class TelegramIMAppConfig(TelegramIMConfig):
    """App-level Telegram bootstrap config with a fixed route."""

    project_dir: str = ""
    session_id: str | None = None
    session_title: str = "Telegram"
    bindings: list["TelegramIMBindingConfig"] = Field(default_factory=list)


class TelegramIMBindingConfig(BaseModel):
    """Static Telegram chat binding."""

    chat_id: str
    thread_id: str | None = None
    project_dir: str
    session_id: str | None = None
    session_title: str | None = None


TelegramIMAppConfig.model_rebuild()

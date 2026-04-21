from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from we0_agent.common.constants.constants import Constants
from we0_agent.core.we0.im.config import TelegramIMConfig

TELEGRAM_ALLOWED_REACTIONS: frozenset[str] = frozenset({
    "👍", "👎", "❤", "🔥", "🥰", "👏", "😁", "🤔", "🤯", "😱", "🤬", "😢", "🎉", "🤩", "🤮",
    "💩", "🙏", "👌", "🕊", "🤡", "🥱", "🥴", "😍", "🐳", "❤‍🔥", "🌚", "🌭", "💯", "🤣", "⚡",
    "🍌", "🏆", "💔", "🤨", "😐", "🍓", "🍾", "💋", "🖕", "😈", "😴", "😭", "🤓", "👻", "👨‍💻",
    "👀", "🎃", "🙈", "😇", "😨", "🤝", "✍", "🤗", "🫡", "🎅", "🎄", "☃", "💅", "🤪", "🗿",
    "🆒", "💘", "🙉", "🦄", "😘", "💊", "🙊", "😎", "👾", "🤷‍♂", "🤷", "🤷‍♀", "😡",
})


class TelegramReactionSupport:
    _ALIASES: ClassVar[dict[str, str]] = {
        "❤️": "❤",
        "🔍": "👀",
        "🎨": "🎉",
        "💪": "👍",
        "🧠": "🤔",
        "😏": "🤔",
        "🚀": "🎉",
        "🛠️": "🫡",
    }
    _EXTRACTION_ORDER: ClassVar[tuple[str, ...]] = (
        "👀",
        "🎉",
        "👍",
        "🫡",
        "🤔",
        "🔥",
        "😂",
        "❤",
    )

    @classmethod
    def normalize(cls, emoji: str | None) -> str | None:
        normalized = str(emoji or "").strip()
        if not normalized:
            return None
        mapped = cls._ALIASES.get(normalized, normalized)
        if mapped in TELEGRAM_ALLOWED_REACTIONS:
            return mapped
        return None

    @classmethod
    def extract_supported(cls, text: str | None) -> str | None:
        normalized = str(text or "").strip()
        if not normalized:
            return None
        for emoji in cls._EXTRACTION_ORDER:
            if emoji in normalized:
                return emoji
        for source, mapped in cls._ALIASES.items():
            if source in normalized:
                return mapped
        return cls.normalize(normalized)


class TelegramChannelEnvConfig(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    bot_token: SecretStr = Field(default=SecretStr(""), alias="TELEGRAM_BOT_TOKEN")
    api_base: str = Field(default="https://api.telegram.org", alias="TELEGRAM_API_BASE")
    proxy_url: str = Field(default="", alias="TELEGRAM_PROXY_URL")
    trust_env: bool = Field(default=True, alias="TELEGRAM_TRUST_ENV")


class TelegramChannelAccessGroupConfig(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    require_mention: bool = Field(default=True, alias="requireMention")
    allow_from: list[str] = Field(default_factory=list, alias="allowFrom")


class TelegramChannelAccessPendingEntry(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    sender_id: str = Field(default="", alias="senderId")
    sender_name: str = Field(default="", alias="senderName")
    sender_username: str = Field(default="", alias="senderUsername")
    chat_id: str = Field(default="", alias="chatId")
    created_at: int = Field(default=0, alias="createdAt")
    expires_at: int = Field(default=0, alias="expiresAt")


class TelegramChannelAccessConfig(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    dm_policy: str = Field(default="pairing", alias="dmPolicy")
    allow_from: list[str] = Field(default_factory=list, alias="allowFrom")
    groups: dict[str, TelegramChannelAccessGroupConfig] = Field(default_factory=dict)
    pending: dict[str, TelegramChannelAccessPendingEntry] = Field(default_factory=dict)
    mention_patterns: list[str] = Field(default_factory=list, alias="mentionPatterns")
    ack_reaction: str = Field(default="", alias="ackReaction")
    reply_to_mode: str = Field(default="first", alias="replyToMode")
    text_chunk_limit: int = Field(default=4000, alias="textChunkLimit")
    chunk_mode: str = Field(default="newline", alias="chunkMode")


class TelegramChannelProfileConfigLoader:
    @staticmethod
    def channel_dir(profile: str | None = None) -> Path:
        return Constants.PathConstants.we0_paths(profile).config_dir / "channels" / "telegram"

    @staticmethod
    def env_path(profile: str | None = None) -> Path:
        return TelegramChannelProfileConfigLoader.channel_dir(profile) / ".env"

    @staticmethod
    def access_path(profile: str | None = None) -> Path:
        return TelegramChannelProfileConfigLoader.channel_dir(profile) / "access.json"

    @staticmethod
    def load_env(profile: str | None = None) -> TelegramChannelEnvConfig:
        path = TelegramChannelProfileConfigLoader.env_path(profile)
        if not path.exists():
            return TelegramChannelEnvConfig()
        payload: dict[str, str] = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            key, separator, value = stripped.partition("=")
            if not separator:
                continue
            payload[key.strip()] = value.strip()
        return TelegramChannelEnvConfig.model_validate(payload)

    @staticmethod
    def load_access(profile: str | None = None) -> TelegramChannelAccessConfig:
        path = TelegramChannelProfileConfigLoader.access_path(profile)
        resolved = Path(path).expanduser()
        if not resolved.exists():
            return TelegramChannelAccessConfig()
        try:
            raw = resolved.read_text(encoding="utf-8").strip()
        except OSError:
            return TelegramChannelAccessConfig()
        if not raw:
            return TelegramChannelAccessConfig()
        return TelegramChannelAccessConfig.model_validate_json(raw)

    @staticmethod
    def save_env(
            config: TelegramChannelEnvConfig,
            profile: str | None = None,
    ) -> Path:
        path = TelegramChannelProfileConfigLoader.env_path(profile)
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            f"TELEGRAM_BOT_TOKEN={config.bot_token.get_secret_value()}",
            f"TELEGRAM_API_BASE={config.api_base}",
            f"TELEGRAM_PROXY_URL={config.proxy_url}",
            f"TELEGRAM_TRUST_ENV={'true' if config.trust_env else 'false'}",
        ]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    @staticmethod
    def save_access(
            config: TelegramChannelAccessConfig,
            profile: str | None = None,
    ) -> Path:
        path = TelegramChannelProfileConfigLoader.access_path(profile)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            config.model_dump_json(by_alias=True, exclude_none=True, indent=2) + "\n",
            encoding="utf-8",
        )
        return path

    @staticmethod
    def load_runtime_config(profile: str | None = None) -> TelegramIMConfig:
        env = TelegramChannelProfileConfigLoader.load_env(profile)
        access = TelegramChannelProfileConfigLoader.load_access(profile)
        return TelegramIMConfig(
            bot_token=env.bot_token,
            use_profile_access=True,
            api_base=env.api_base,
            proxy_url=env.proxy_url,
            trust_env=env.trust_env,
            allowed_chat_ids=list(access.groups.keys()),
            allowed_user_ids=list(access.allow_from),
            require_mention_in_groups=all(
                group.require_mention
                for group in access.groups.values()
            ) if access.groups else True,
            allow_group_replies=True,
        )

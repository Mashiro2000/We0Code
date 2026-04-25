from __future__ import annotations

from pathlib import Path

import aiofiles
from pydantic import BaseModel, ConfigDict, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.utils.lock import Lock


class TelegramGroupSettings(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    reaction_rate: float = Field(default=0.6, alias="reactionRate")
    random_boost_rate: float = Field(default=0.2, alias="randomBoostRate")


class TelegramGroupSettingsDocument(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    defaults: TelegramGroupSettings = Field(default_factory=TelegramGroupSettings)
    groups: dict[str, TelegramGroupSettings] = Field(default_factory=dict)


class TelegramGroupSettingsStorage:
    @classmethod
    def path(cls) -> Path:
        return Path(Constants.PathConstants.we0_telegram_path) / "group-settings.json"

    @classmethod
    async def read(cls) -> TelegramGroupSettingsDocument:
        path = cls.path()
        if not path.is_file():
            return TelegramGroupSettingsDocument()
        async with await Lock.read(path.as_posix()):
            async with aiofiles.open(path, "r", encoding="utf-8") as handle:
                raw = await handle.read()
        if not raw.strip():
            return TelegramGroupSettingsDocument()
        try:
            return TelegramGroupSettingsDocument.model_validate_json(raw)
        except Exception:
            return TelegramGroupSettingsDocument()

    @classmethod
    async def write(
            cls,
            document: TelegramGroupSettingsDocument,
    ) -> TelegramGroupSettingsDocument:
        path = cls.path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = document.model_dump_json(
            indent=2,
            by_alias=True,
            exclude_none=True,
        )
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "w", encoding="utf-8") as handle:
                await handle.write(payload + "\n")
        return document

    @classmethod
    async def resolve(cls, chat_id: str) -> TelegramGroupSettings:
        document = await cls.read()
        defaults = document.defaults
        override = document.groups.get(str(chat_id))
        if override is None:
            return defaults
        return defaults.model_copy(update=override.model_dump(exclude_unset=True))

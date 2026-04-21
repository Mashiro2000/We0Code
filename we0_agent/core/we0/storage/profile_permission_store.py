from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import cast

import aiofiles

from we0_agent.common.domain.entities.permission import Ruleset
from we0_agent.common.settings.models import PermissionSettings
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.config.layered_config import LayeredConfigHelper
from we0_agent.core.utils.lock import Lock


class We0ProfilePermissionStore:
    @staticmethod
    def path(profile: str | None = None) -> Path:
        return SettingsStore.resolve_profile_settings_path(profile)

    @classmethod
    async def read_rules(cls, profile: str | None = None) -> Ruleset:
        payload = await cls._read_payload(profile)
        raw_permission = LayeredConfigHelper.read_named_section_from_payload(
            payload,
            "common.permission",
        )
        if raw_permission is None:
            return []
        try:
            settings = PermissionSettings.model_validate(raw_permission)
        except Exception:
            return []
        return [rule.model_copy(deep=True) for rule in settings.to_ruleset()]

    @classmethod
    async def add_allow_rules(
            cls,
            ruleset: Ruleset,
            profile: str | None = None,
    ) -> Ruleset:
        current = await cls.read_rules(profile)
        merged = [rule.model_copy(deep=True) for rule in current]
        existing_keys = {
            (rule.permission, rule.pattern, rule.action)
            for rule in merged
        }
        for rule in ruleset:
            key = (rule.permission, rule.pattern, rule.action)
            if key in existing_keys:
                continue
            merged.append(rule.model_copy(deep=True))
            existing_keys.add(key)
        await cls.write_rules(merged, profile)
        return merged

    @classmethod
    async def clear_rules(cls, profile: str | None = None) -> int:
        current = await cls.read_rules(profile)
        await cls.write_rules([], profile)
        return len(current)

    @classmethod
    async def write_rules(
            cls,
            ruleset: Ruleset,
            profile: str | None = None,
    ) -> None:
        path = cls.path(profile)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = await cls._read_payload(profile)
        if ruleset:
            LayeredConfigHelper.write_named_section_to_payload(
                payload,
                "common.permission",
                PermissionSettings.from_ruleset(ruleset).root,
            )
        else:
            LayeredConfigHelper.write_named_section_to_payload(
                payload,
                "common.permission",
                None,
            )

        encoded = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "w", encoding="utf-8") as handle:
                await handle.write(encoded)
        SettingsStore.clear_cache()

    @classmethod
    async def _read_payload(
            cls,
            profile: str | None = None,
    ) -> dict[str, object]:
        path = cls.path(profile)
        if not path.is_file():
            return {}
        async with await Lock.read(path.as_posix()):
            async with aiofiles.open(path, "r", encoding="utf-8") as handle:
                raw = (await handle.read()).strip()
        if not raw:
            return {}
        try:
            payload = json.loads(raw)
        except Exception:
            return {}
        if not isinstance(payload, Mapping):
            return {}
        return {
            str(key): value
            for key, value in cast(Mapping[object, object], payload).items()
        }

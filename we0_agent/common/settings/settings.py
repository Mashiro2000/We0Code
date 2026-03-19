from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, ClassVar, cast

from pydantic import BaseModel, SecretStr
from pydantic_settings import JsonConfigSettingsSource

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.models import (
    ProjectSettings,
)
from we0_agent.core.project.instance import Instance


class SettingsStore:
    _cache: ClassVar[dict[str, ProjectSettings]] = {}

    @classmethod
    def current(
            cls,
            project_root: str | os.PathLike[str] | None = None,
            *,
            refresh: bool = False,
    ) -> ProjectSettings:
        settings_path = cls.resolve_settings_path(project_root)
        key = str(settings_path)
        if refresh or key not in cls._cache:
            cls._cache[key] = cls._load_project_settings(settings_path)
        return cls._cache[key]

    @classmethod
    def refresh(
            cls,
            project_root: str | os.PathLike[str] | None = None,
    ) -> ProjectSettings:
        return cls.current(project_root, refresh=True)

    @classmethod
    def clear_cache(cls) -> None:
        cls._cache.clear()

    @classmethod
    def resolve_project_root(
            cls,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Path:
        if project_root is not None:
            return Path(project_root).expanduser().resolve()

        try:
            resolved = Path(Instance.project().worktree).expanduser().resolve()
            if str(resolved) != "/":
                return resolved
        except Exception:
            pass

        return Path(Constants.PathConstants.RootPath).resolve()

    @classmethod
    def resolve_settings_path(
            cls,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Path:
        return cls.resolve_project_root(project_root) / "resources" / "settings.json"

    @classmethod
    def save(
            cls,
            settings: ProjectSettings,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Path:
        settings_path = cls.resolve_settings_path(project_root or settings.project_root)
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        payload = cls._to_plain_data(settings)
        settings_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        cls.clear_cache()
        cls.refresh(settings_path.parent.parent)
        return settings_path

    @classmethod
    def set_default_chat_model_selection(
            cls,
            provider_id: str,
            model_id: str,
            project_root: str | os.PathLike[str] | None = None,
    ) -> ProjectSettings:
        settings = cls.current(project_root)
        settings.chat.default.provider_id = provider_id
        settings.chat.default.model_id = model_id
        cls.save(settings, project_root)
        return cls.current(project_root, refresh=True)

    @classmethod
    def set_chat_model_tier_selection(
            cls,
            tier: str,
            provider_id: str,
            model_id: str,
            project_root: str | os.PathLike[str] | None = None,
    ) -> ProjectSettings:
        key = tier.strip().lower()
        if key not in {"fast", "pro", "max"}:
            raise ValueError(f"unsupported model tier: {tier!r}")

        settings = cls.current(project_root)
        ref = getattr(settings.chat.tiers, key)
        ref.provider_id = provider_id
        ref.model_id = model_id
        cls.save(settings, project_root)
        return cls.current(project_root, refresh=True)

    @classmethod
    def set_chat_reasoning_enabled(
            cls,
            enabled: bool,
            project_root: str | os.PathLike[str] | None = None,
    ) -> ProjectSettings:
        settings = cls.current(project_root)
        settings.chat.reasoning.enabled = bool(enabled)
        cls.save(settings, project_root)
        return cls.current(project_root, refresh=True)

    @classmethod
    def _load_project_settings(cls, settings_path: Path) -> ProjectSettings:
        raw = cls._load_json_settings(settings_path)
        settings = ProjectSettings.model_validate(raw)
        return settings.bind_paths(
            project_root=settings_path.parent.parent,
            settings_path=settings_path,
        )

    @staticmethod
    def _load_json_settings(settings_path: Path) -> dict[str, Any]:
        if not settings_path.exists():
            return {}
        source = JsonConfigSettingsSource(
            ProjectSettings,
            json_file=settings_path,
            json_file_encoding="utf-8",
        )
        return dict(source())

    @classmethod
    def _to_plain_data(cls, value: Any) -> Any:
        if isinstance(value, SecretStr):
            return value.get_secret_value()
        if isinstance(value, BaseModel):
            return {
                key: cls._to_plain_data(getattr(value, key))
                for key in cast(dict[str, Any], value.__class__.model_fields)
                if getattr(value, key) is not None
            }
        if isinstance(value, dict):
            return {
                str(key): cls._to_plain_data(item)
                for key, item in value.items()
                if item is not None
            }
        if isinstance(value, list):
            return [cls._to_plain_data(item) for item in value]
        return value

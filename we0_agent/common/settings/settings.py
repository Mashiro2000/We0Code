from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, ClassVar, cast

from pydantic import BaseModel, SecretStr

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.models import (
    ProjectSettings,
)
from we0_agent.core.config.layered_config import LayeredConfigHelper
from we0_agent.core.project.instance import Instance
from we0_agent.core.project.project import Project


class SettingsStore:
    _cache: ClassVar[dict[str, ProjectSettings]] = {}

    @classmethod
    def current(
            cls,
            project_root: str | os.PathLike[str] | None = None,
            *,
            refresh: bool = False,
    ) -> ProjectSettings:
        config_path = cls.resolve_settings_path(project_root)
        key = str(config_path)
        if refresh or key not in cls._cache:
            cls._cache[key] = cls._load_project_settings(config_path)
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
            return Path(Project.resolve_root_sync(
                str(project_root),
                fallback_markers=(
                    Constants.PathConstants.ProjectConfigDirName,
                    ".git",
                ),
            )).expanduser().resolve()

        try:
            resolved = Path(Instance.project().worktree).expanduser().resolve()
            if str(resolved) != "/":
                return resolved
        except Exception:
            pass

        return Path(Project.resolve_root_sync(
            Constants.PathConstants.RootPath,
            fallback_markers=(
                Constants.PathConstants.ProjectConfigDirName,
                ".git",
            ),
        )).resolve()

    @classmethod
    def resolve_settings_path(
            cls,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Path:
        return LayeredConfigHelper.project_config_path(cls.resolve_project_root(project_root))

    @classmethod
    def resolve_user_settings_path(cls) -> Path:
        return LayeredConfigHelper.user_config_path()

    @classmethod
    def resolve_config_paths(
            cls,
            project_root: str | os.PathLike[str] | None = None,
    ) -> tuple[Path, ...]:
        project_path = cls.resolve_settings_path(project_root)
        user_path = cls.resolve_user_settings_path()
        return user_path, project_path

    @classmethod
    def save(
            cls,
            settings: ProjectSettings,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Path:
        config_path = cls.resolve_settings_path(project_root or settings.project_root)
        config_path.parent.mkdir(parents=True, exist_ok=True)
        payload = cls._preserve_unknown_sections(
            base=LayeredConfigHelper.load_json_object(config_path),
            settings=settings,
        )
        config_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        cls.clear_cache()
        cls.refresh(config_path.parent.parent)
        return config_path

    @classmethod
    def set_default_chat_model_selection(
            cls,
            provider_id: str,
            model_id: str,
            project_root: str | os.PathLike[str] | None = None,
    ) -> ProjectSettings:
        from we0_agent.common.settings.models import ModelRef

        settings = cls.current(project_root)
        settings.chat.default = ModelRef(provider=provider_id, model=model_id)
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

        from we0_agent.common.settings.models import ModelRef

        settings = cls.current(project_root)
        setattr(settings.chat.tiers, key, ModelRef(provider=provider_id, model=model_id))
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
    def set_acp_permission_mode(
            cls,
            permission_mode: str,
            project_root: str | os.PathLike[str] | None = None,
    ) -> ProjectSettings:
        settings = cls.current(project_root)
        settings.runtime.acp.permission_mode = permission_mode  # type: ignore[assignment]
        cls.save(settings, project_root)
        return cls.current(project_root, refresh=True)

    @classmethod
    def set_acp_reasoning_visibility(
            cls,
            reasoning_visibility: str,
            project_root: str | os.PathLike[str] | None = None,
    ) -> ProjectSettings:
        settings = cls.current(project_root)
        settings.runtime.acp.reasoning_visibility = reasoning_visibility  # type: ignore[assignment]
        cls.save(settings, project_root)
        return cls.current(project_root, refresh=True)

    @classmethod
    def set_acp_usage_updates(
            cls,
            usage_updates: str,
            project_root: str | os.PathLike[str] | None = None,
    ) -> ProjectSettings:
        settings = cls.current(project_root)
        settings.runtime.acp.usage_updates = usage_updates  # type: ignore[assignment]
        cls.save(settings, project_root)
        return cls.current(project_root, refresh=True)

    @classmethod
    def _load_project_settings(cls, config_path: Path) -> ProjectSettings:
        raw = cls._load_merged_settings(config_path)
        settings = ProjectSettings.model_validate(raw)
        settings = settings.bind_paths(
            project_root=config_path.parent.parent,
            config_path=config_path,
        )
        return settings

    @classmethod
    def _load_merged_settings(cls, settings_path: Path) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        for path in cls.resolve_config_paths(settings_path.parent.parent):
            merged = cls._deep_merge(merged, LayeredConfigHelper.load_json_object(path))
        return merged

    @staticmethod
    def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
        merged = dict(base)
        for key, value in override.items():
            existing = merged.get(key)
            if isinstance(existing, dict) and isinstance(value, dict):
                merged[key] = SettingsStore._deep_merge(existing, value)
            else:
                merged[key] = value
        return merged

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

    @classmethod
    def _preserve_unknown_sections(
            cls,
            *,
            base: dict[str, object],
            settings: ProjectSettings,
    ) -> dict[str, object]:
        payload = dict(base)
        settings_payload = cast(dict[str, object], cls._to_plain_data(settings))
        for field_name in ProjectSettings.model_fields:
            if field_name in settings_payload:
                payload[field_name] = settings_payload[field_name]
            else:
                payload.pop(field_name, None)
        return payload

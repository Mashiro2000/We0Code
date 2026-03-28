from __future__ import annotations

import os
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar, Literal, cast

from pydantic import BaseModel, SecretStr

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.permission import Ruleset
from we0_agent.common.settings.models import PermissionSettings, ProjectSettings
from we0_agent.core.config.layered_config import LayeredConfigHelper
from we0_agent.core.project.instance import Instance
from we0_agent.core.project.project import Project


class SettingsPayloadBuilder:
    _MISSING = object()

    @staticmethod
    def to_plain_data(value: Any) -> Any:
        if isinstance(value, SecretStr):
            return value.get_secret_value()
        if isinstance(value, BaseModel):
            return SettingsPayloadBuilder.to_plain_data(
                value.model_dump(mode="python", by_alias=True, exclude_none=True)
            )
        if isinstance(value, dict):
            return {
                str(key): SettingsPayloadBuilder.to_plain_data(item)
                for key, item in value.items()
                if item is not None
            }
        if isinstance(value, list):
            return [SettingsPayloadBuilder.to_plain_data(item) for item in value]
        return value

    @staticmethod
    def build_project_override(
            *,
            current_payload: dict[str, object],
            baseline_payload: dict[str, object],
    ) -> dict[str, object]:
        payload: dict[str, object] = {}
        for field_name in ProjectSettings.model_fields:
            current_value = current_payload.get(field_name, SettingsPayloadBuilder._MISSING)
            baseline_value = baseline_payload.get(field_name, SettingsPayloadBuilder._MISSING)
            diff_value = SettingsPayloadBuilder._diff_value(current_value, baseline_value)
            if diff_value is not SettingsPayloadBuilder._MISSING:
                payload[field_name] = diff_value
        return payload

    @staticmethod
    def _diff_value(current: object, baseline: object) -> object:
        if current is SettingsPayloadBuilder._MISSING:
            return SettingsPayloadBuilder._MISSING
        if baseline is SettingsPayloadBuilder._MISSING:
            return current
        if isinstance(current, Mapping) and isinstance(baseline, Mapping):
            nested = LayeredConfigHelper.diff_mapping(
                cast(Mapping[str, object], current),
                cast(Mapping[str, object], baseline),
            )
            if nested:
                return nested
            return SettingsPayloadBuilder._MISSING
        if current == baseline:
            return SettingsPayloadBuilder._MISSING
        return current


class SettingsStore:
    _cache: ClassVar[dict[str, ProjectSettings]] = {}
    _resolved_project_roots: ClassVar[dict[str, str]] = {}
    DEFAULT_TEMPLATE_PATH: ClassVar[Path | None] = None

    @classmethod
    async def preload(
            cls,
            directory: str | os.PathLike[str],
            *,
            project_root: str | os.PathLike[str] | None = None,
            refresh: bool = False,
    ) -> ProjectSettings:
        normalized_directory = Path(directory).expanduser().resolve()
        resolved_project_root = await cls._resolve_project_root_async(
            normalized_directory,
            project_root=project_root,
        )
        cls._remember_project_root(
            directory=normalized_directory,
            project_root=resolved_project_root,
        )

        settings = cls.current(resolved_project_root, refresh=refresh)
        if cls._has_project_workdir(settings.project_payload):
            return settings

        settings.paths.workdir = cls._infer_project_workdir_value(
            directory=normalized_directory,
            project_root=resolved_project_root,
        )
        cls.save(settings, resolved_project_root)
        return cls.current(resolved_project_root, refresh=True)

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
    def current_for_directory(
            cls,
            directory: str | os.PathLike[str],
            *,
            refresh: bool = False,
    ) -> ProjectSettings:
        normalized_directory = Path(directory).expanduser().resolve()
        cached_root = cls._cached_project_root(normalized_directory)
        if cached_root is not None:
            return cls.current(cached_root, refresh=refresh)

        try:
            instance_root = Path(Instance.worktree()).expanduser().resolve()
            normalized_directory.relative_to(instance_root)
        except Exception as exc:
            raise RuntimeError(
                f"project root for directory {normalized_directory} is not available; "
                "call SettingsStore.preload() from an initialized project context first"
            ) from exc

        cls._remember_project_root(
            directory=normalized_directory,
            project_root=instance_root,
        )
        project_root = instance_root
        return cls.current(project_root, refresh=refresh)

    @classmethod
    def refresh(
            cls,
            project_root: str | os.PathLike[str] | None = None,
    ) -> ProjectSettings:
        return cls.current(project_root, refresh=True)

    @classmethod
    def clear_cache(cls) -> None:
        cls._cache.clear()
        cls._resolved_project_roots.clear()

    @classmethod
    def resolve_project_root(
            cls,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Path:
        if project_root is not None:
            cached_root = cls._cached_project_root(project_root)
            if cached_root is not None:
                return cached_root
            return Path(project_root).expanduser().resolve()

        try:
            resolved = Path(Instance.worktree()).expanduser().resolve()
            if str(resolved) != "/":
                return resolved
        except Exception:
            pass

        return Path(Constants.PathConstants.RootPath).expanduser().resolve()

    @classmethod
    def resolve_settings_path(
            cls,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Path:
        return LayeredConfigHelper.project_settings_path(
            cls.resolve_project_root(project_root),
        )

    @classmethod
    def resolve_user_settings_path(cls) -> Path:
        return LayeredConfigHelper.user_settings_path()

    @classmethod
    def ensure_settings_file(cls) -> Path:
        settings_path = cls.resolve_user_settings_path()
        if settings_path.exists():
            return settings_path

        template_path = cls._default_template_path()
        settings_path.parent.mkdir(parents=True, exist_ok=True)

        if template_path.exists():
            shutil.copy2(template_path, settings_path)
        else:
            payload = cast(
                dict[str, object],
                SettingsPayloadBuilder.to_plain_data(ProjectSettings.model_validate({})),
            )
            LayeredConfigHelper.save_json_value(settings_path, payload)

        cls.clear_cache()
        return settings_path

    @classmethod
    def resolve_config_paths(
            cls,
            project_root: str | os.PathLike[str] | None = None,
    ) -> tuple[Path, ...]:
        return LayeredConfigHelper.settings_paths(project_root=cls.resolve_project_root(project_root))

    @classmethod
    def save(
            cls,
            settings: ProjectSettings,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Path:
        resolved_project_root = cls.resolve_project_root(project_root or settings.project_root)
        config_path = cls.resolve_settings_path(resolved_project_root)
        base_project_payload = settings.project_payload or LayeredConfigHelper.load_json_object(config_path)
        baseline_payload = settings.baseline_payload or cls._load_user_settings_payload()
        settings_payload = cast(dict[str, object], SettingsPayloadBuilder.to_plain_data(settings))
        project_override = SettingsPayloadBuilder.build_project_override(
            current_payload=settings_payload,
            baseline_payload=baseline_payload,
        )
        payload = cls._preserve_unknown_sections(
            base=base_project_payload,
            settings_payload=project_override,
        )
        LayeredConfigHelper.save_json_value(config_path, payload)
        cls._cache.clear()
        cls.refresh(resolved_project_root)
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
            permission_mode: Literal["ask", "allow_once", "bypass", "reject"],
            project_root: str | os.PathLike[str] | None = None,
    ) -> ProjectSettings:
        settings = cls.current(project_root)
        settings.runtime.acp.permission_mode = permission_mode  # type: ignore[assignment]
        cls.save(settings, project_root)
        return cls.current(project_root, refresh=True)

    @classmethod
    def set_acp_reasoning_visibility(
            cls,
            reasoning_visibility: Literal["show", "hide"],
            project_root: str | os.PathLike[str] | None = None,
    ) -> ProjectSettings:
        settings = cls.current(project_root)
        settings.runtime.acp.reasoning_visibility = reasoning_visibility  # type: ignore[assignment]
        cls.save(settings, project_root)
        return cls.current(project_root, refresh=True)

    @classmethod
    def set_acp_usage_updates(
            cls,
            usage_updates: Literal["on", "off"],
            project_root: str | os.PathLike[str] | None = None,
    ) -> ProjectSettings:
        settings = cls.current(project_root)
        settings.runtime.acp.usage_updates = usage_updates  # type: ignore[assignment]
        cls.save(settings, project_root)
        return cls.current(project_root, refresh=True)

    @classmethod
    def set_permission_rules(
            cls,
            ruleset: Ruleset,
            project_root: str | os.PathLike[str] | None = None,
    ) -> ProjectSettings:
        settings = cls.current(project_root)
        settings.permission = (
            PermissionSettings.defaults()
            if not ruleset
            else PermissionSettings.from_ruleset(ruleset)
        )
        cls.save(settings, project_root)
        return cls.current(project_root, refresh=True)

    @classmethod
    def _load_project_settings(cls, config_path: Path) -> ProjectSettings:
        user_payload = cls._load_user_settings_payload()
        project_payload = LayeredConfigHelper.load_json_object(config_path)
        merged_payload = cls._load_merged_settings(config_path)
        settings = ProjectSettings.model_validate(merged_payload)
        return settings.bind_runtime_state(
            project_root=config_path.parent.parent,
            config_path=config_path,
            baseline_payload=user_payload,
            project_payload=project_payload,
        )

    @classmethod
    def _load_merged_settings(cls, settings_path: Path) -> dict[str, object]:
        merged: dict[str, object] = {}
        for path in cls.resolve_config_paths(settings_path.parent.parent):
            merged = LayeredConfigHelper.deep_merge_mapping(
                merged,
                LayeredConfigHelper.load_json_object(path),
            )
        return merged

    @classmethod
    def _load_user_settings_payload(cls) -> dict[str, object]:
        user_payload = LayeredConfigHelper.load_json_object(cls.resolve_user_settings_path())
        user_settings = ProjectSettings.model_validate(user_payload)
        return cast(dict[str, object], SettingsPayloadBuilder.to_plain_data(user_settings))

    @classmethod
    def _preserve_unknown_sections(
            cls,
            *,
            base: dict[str, object],
            settings_payload: dict[str, object],
    ) -> dict[str, object]:
        payload = dict(base)
        for field_name in ProjectSettings.model_fields:
            if field_name in settings_payload:
                payload[field_name] = settings_payload[field_name]
            else:
                payload.pop(field_name, None)
        return payload

    @classmethod
    async def _resolve_project_root_async(
            cls,
            directory: Path,
            *,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Path:
        if project_root is not None:
            return Path(project_root).expanduser().resolve()
        result = await Project.from_directory(directory.as_posix())
        return Path(result.sandbox).expanduser().resolve()

    @classmethod
    def _remember_project_root(
            cls,
            *,
            directory: Path,
            project_root: Path,
    ) -> None:
        normalized_root = project_root.expanduser().resolve().as_posix()
        cls._resolved_project_roots[directory.expanduser().resolve().as_posix()] = normalized_root
        cls._resolved_project_roots[normalized_root] = normalized_root

    @classmethod
    def _cached_project_root(
            cls,
            project_root: str | os.PathLike[str],
    ) -> Path | None:
        normalized = Path(project_root).expanduser().resolve().as_posix()
        cached = cls._resolved_project_roots.get(normalized)
        if cached is None:
            return None
        return Path(cached)

    @staticmethod
    def _has_project_workdir(project_payload: Mapping[str, object]) -> bool:
        paths_value = project_payload.get("paths")
        if not isinstance(paths_value, Mapping):
            return False
        typed_paths = cast(Mapping[str, object], paths_value)
        workdir_value = typed_paths.get("workdir")
        return isinstance(workdir_value, str) and bool(workdir_value.strip())

    @staticmethod
    def _infer_project_workdir_value(
            *,
            directory: Path,
            project_root: Path,
    ) -> str:
        derived = directory.expanduser().resolve()
        try:
            relative = derived.relative_to(project_root)
        except ValueError:
            return derived.as_posix()
        return "." if relative == Path(".") else relative.as_posix()

    @classmethod
    def _default_template_path(cls) -> Path:
        if cls.DEFAULT_TEMPLATE_PATH is not None:
            return cls.DEFAULT_TEMPLATE_PATH
        return Path(Constants.PathConstants.ResourcesPath) / Constants.PathConstants.SettingsFileName

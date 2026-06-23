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
from we0_agent.common.settings.ui_theme import ThemeSetting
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
    _PROFILE_IGNORED_COMMON_KEYS: ClassVar[frozenset[str]] = frozenset({
        "providers",
        "services",
        "mcp_servers",
        "lsp_servers",
        "plugins",
    })
    _PROJECT_EXPLICIT_BOOL_PATHS: ClassVar[tuple[tuple[str, ...], ...]] = (
        ("code", "runtime", "mouse_tracking"),
    )
    _PROFILE_EXPLICIT_BOOL_PATHS: ClassVar[tuple[tuple[str, ...], ...]] = (
        ("we0", "heartbeat", "enabled"),
        ("we0", "memory", "enabled"),
    )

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
        if cls._is_companion_profile_path(
                directory=normalized_directory,
                project_root=resolved_project_root,
        ):
            return settings
        if cls._has_project_workdir(settings.project_payload):
            return settings

        settings.code.paths.workdir = cls._infer_project_workdir_value(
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
    def current_user(
            cls,
            *,
            refresh: bool = False,
    ) -> ProjectSettings:
        settings_path = cls.resolve_user_settings_path()
        key = f"user::{settings_path}"
        if refresh or key not in cls._cache:
            cls._cache[key] = cls._load_user_settings(settings_path)
        return cls._cache[key]

    @classmethod
    def current_profile(
            cls,
            profile: str | None = None,
            *,
            refresh: bool = False,
    ) -> ProjectSettings:
        settings_path = cls.resolve_profile_settings_path(profile)
        key = f"profile::{settings_path}"
        if refresh or key not in cls._cache:
            cls._cache[key] = cls._load_profile_settings(settings_path)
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

        return Path(Constants.PathConstants.root_path).expanduser().resolve()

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
    def resolve_profile_settings_path(
            cls,
            profile: str | None = None,
    ) -> Path:
        return Constants.PathConstants.we0_paths(profile).config_dir / Constants.PathConstants.settings_file_name

    @classmethod
    def ensure_settings_file(cls) -> Path:
        settings_path = cls.resolve_user_settings_path()
        if settings_path.exists():
            cls._backfill_default_mcp_servers(settings_path)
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
    def _backfill_default_mcp_servers(cls, settings_path: Path) -> None:
        template_path = cls._default_template_path()
        if not template_path.exists():
            return

        section_name = Constants.PathConstants.mcp_servers_section_name
        payload = LayeredConfigHelper.load_json_object(settings_path)
        current_mcp_servers = LayeredConfigHelper.read_named_mapping_from_payload(
            payload,
            section_name,
        )
        if current_mcp_servers:
            return

        template_payload = LayeredConfigHelper.load_json_object(template_path)
        default_mcp_servers = LayeredConfigHelper.read_named_mapping_from_payload(
            template_payload,
            section_name,
        )
        if not default_mcp_servers:
            return

        LayeredConfigHelper.write_named_section_to_payload(
            payload,
            section_name,
            default_mcp_servers,
        )
        LayeredConfigHelper.save_json_value(settings_path, payload)
        cls.clear_cache()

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
        project_override = cls._preserve_explicit_project_bools(
            current_payload=settings_payload,
            project_override=project_override,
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
    def save_user(
            cls,
            settings: ProjectSettings,
    ) -> Path:
        config_path = cls.resolve_user_settings_path()
        base_payload = LayeredConfigHelper.load_json_object(config_path)
        settings_payload = cast(dict[str, object], SettingsPayloadBuilder.to_plain_data(settings))
        payload = cls._preserve_unknown_sections(
            base=base_payload,
            settings_payload=settings_payload,
        )
        LayeredConfigHelper.save_json_value(config_path, payload)
        cls._cache.clear()
        cls.current_user(refresh=True)
        return config_path

    @classmethod
    def save_profile(
            cls,
            settings: ProjectSettings,
            profile: str | None = None,
    ) -> Path:
        config_path = cls.resolve_profile_settings_path(profile)
        base_payload = cls._sanitize_profile_payload(
            settings.project_payload or LayeredConfigHelper.load_json_object(config_path)
        )
        baseline_payload = settings.baseline_payload or cls._load_user_settings_payload()
        settings_payload = cls._sanitize_profile_payload(cast(
            dict[str, object],
            SettingsPayloadBuilder.to_plain_data(settings),
        ))
        profile_override = SettingsPayloadBuilder.build_project_override(
            current_payload=settings_payload,
            baseline_payload=baseline_payload,
        )
        profile_override = cls._sanitize_profile_payload(profile_override)
        profile_override = cls._preserve_explicit_profile_bools(
            base_payload=base_payload,
            current_payload=settings_payload,
            profile_override=profile_override,
        )
        payload = cls._preserve_unknown_sections(
            base=base_payload,
            settings_payload=profile_override,
        )
        LayeredConfigHelper.save_json_value(config_path, payload)
        cls._cache.clear()
        cls.current_profile(profile, refresh=True)
        return config_path

    @classmethod
    def seed_profile_runtime_preferences(
            cls,
            payload: Mapping[str, object] | None,
            *,
            heartbeat_enabled: bool,
            memory_enabled: bool,
    ) -> dict[str, object]:
        seeded = cls._sanitize_profile_payload(payload or {})
        cls._set_nested_mapping_value(
            seeded,
            ("we0", "heartbeat", "enabled"),
            bool(heartbeat_enabled),
        )
        cls._set_nested_mapping_value(
            seeded,
            ("we0", "memory", "enabled"),
            bool(memory_enabled),
        )
        return seeded

    @classmethod
    def save_profile_runtime_preferences(
            cls,
            *,
            heartbeat_enabled: bool,
            memory_enabled: bool,
            profile: str | None = None,
    ) -> Path:
        settings = cls.current_profile(profile)
        settings.we0.heartbeat.enabled = heartbeat_enabled
        settings.we0.memory.enabled = memory_enabled
        settings.bind_runtime_state(
            project_root=Path(settings.project_root),
            config_path=Path(settings.config_path),
            baseline_payload=settings.baseline_payload,
            project_payload=cls.seed_profile_runtime_preferences(
                settings.project_payload,
                heartbeat_enabled=heartbeat_enabled,
                memory_enabled=memory_enabled,
            ),
        )
        return cls.save_profile(settings, profile)

    @classmethod
    def set_default_chat_model_selection(
            cls,
            provider_id: str,
            model_id: str,
            project_root: str | os.PathLike[str] | None = None,
    ) -> ProjectSettings:
        from we0_agent.common.settings.models import ModelRef

        settings = cls.current(project_root)
        settings.common.chat.default = ModelRef(provider=provider_id, model=model_id)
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
        setattr(settings.common.chat.tiers, key, ModelRef(provider=provider_id, model=model_id))
        cls.save(settings, project_root)
        return cls.current(project_root, refresh=True)

    @classmethod
    def set_chat_reasoning_enabled(
            cls,
            enabled: bool,
            project_root: str | os.PathLike[str] | None = None,
    ) -> ProjectSettings:
        settings = cls.current(project_root)
        settings.common.chat.reasoning.enabled = bool(enabled)
        cls.save(settings, project_root)
        return cls.current(project_root, refresh=True)

    @classmethod
    def set_acp_permission_mode(
            cls,
            permission_mode: Literal["ask", "allow_once", "bypass", "reject"],
            project_root: str | os.PathLike[str] | None = None,
    ) -> ProjectSettings:
        settings = cls.current(project_root)
        settings.code.acp.permission_mode = permission_mode
        cls.save(settings, project_root)
        return cls.current(project_root, refresh=True)

    @classmethod
    def set_acp_reasoning_visibility(
            cls,
            reasoning_visibility: Literal["show", "hide"],
            project_root: str | os.PathLike[str] | None = None,
    ) -> ProjectSettings:
        settings = cls.current(project_root)
        settings.code.acp.reasoning_visibility = reasoning_visibility
        cls.save(settings, project_root)
        return cls.current(project_root, refresh=True)

    @classmethod
    def set_acp_usage_updates(
            cls,
            usage_updates: Literal["on", "off"],
            project_root: str | os.PathLike[str] | None = None,
    ) -> ProjectSettings:
        settings = cls.current(project_root)
        settings.code.acp.usage_updates = usage_updates
        cls.save(settings, project_root)
        return cls.current(project_root, refresh=True)

    @classmethod
    def set_theme_setting(
            cls,
            theme: ThemeSetting,
    ) -> ProjectSettings:
        settings = cls.current_user()
        settings.common.theme = theme
        cls.save_user(settings)
        return cls.current_user(refresh=True)

    @classmethod
    def set_syntax_highlighting_disabled(
            cls,
            disabled: bool,
    ) -> ProjectSettings:
        settings = cls.current_user()
        settings.common.syntax_highlighting_disabled = bool(disabled)
        cls.save_user(settings)
        return cls.current_user(refresh=True)

    @classmethod
    def set_permission_rules(
            cls,
            ruleset: Ruleset,
            project_root: str | os.PathLike[str] | None = None,
    ) -> ProjectSettings:
        settings = cls.current(project_root)
        settings.common.permission = (
            PermissionSettings.defaults()
            if not ruleset
            else PermissionSettings.from_ruleset(ruleset)
        )
        cls.save(settings, project_root)
        return cls.current(project_root, refresh=True)

    @classmethod
    def set_profile_permission_rules(
            cls,
            ruleset: Ruleset,
            profile: str | None = None,
    ) -> ProjectSettings:
        settings = cls.current_profile(profile)
        settings.common.permission = (
            PermissionSettings.defaults()
            if not ruleset
            else PermissionSettings.from_ruleset(ruleset)
        )
        cls.save_profile(settings, profile)
        return cls.current_profile(profile, refresh=True)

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
    def _load_user_settings(cls, config_path: Path) -> ProjectSettings:
        user_payload = LayeredConfigHelper.load_json_object(config_path)
        settings = ProjectSettings.model_validate(user_payload)
        return settings.bind_runtime_state(
            project_root=config_path.parent,
            config_path=config_path,
            baseline_payload=user_payload,
            project_payload={},
        )

    @classmethod
    def _load_profile_settings(cls, config_path: Path) -> ProjectSettings:
        user_payload = cls._load_user_settings_payload()
        profile_payload = cls._sanitize_profile_payload(LayeredConfigHelper.load_json_object(config_path))
        merged_payload = cls._load_merged_profile_settings(config_path)
        settings = ProjectSettings.model_validate(merged_payload)
        return settings.bind_runtime_state(
            project_root=config_path.parent,
            config_path=config_path,
            baseline_payload=user_payload,
            project_payload=profile_payload,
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
    def _load_merged_profile_settings(cls, settings_path: Path) -> dict[str, object]:
        merged: dict[str, object] = {}
        for index, path in enumerate((cls.resolve_user_settings_path(), settings_path)):
            payload = LayeredConfigHelper.load_json_object(path)
            if index == 1:
                payload = cls._sanitize_profile_payload(payload)
            merged = LayeredConfigHelper.deep_merge_mapping(
                merged,
                payload,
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
        code_value = project_payload.get("code")
        if not isinstance(code_value, Mapping):
            return False
        typed_code = cast(Mapping[str, object], code_value)
        paths_value = typed_code.get("paths")
        if not isinstance(paths_value, Mapping):
            return False
        typed_paths = cast(Mapping[str, object], paths_value)
        workdir_value = typed_paths.get("workdir")
        return isinstance(workdir_value, str) and bool(workdir_value.strip())

    @staticmethod
    def _is_companion_profile_path(
            *,
            directory: Path,
            project_root: Path,
    ) -> bool:
        profiles_root = Path(Constants.PathConstants.profiles_path).expanduser().resolve()
        for candidate in (directory.expanduser().resolve(), project_root.expanduser().resolve()):
            try:
                candidate.relative_to(profiles_root)
                return True
            except ValueError:
                continue
        return False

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
        return Path(Constants.PathConstants.resources_path) / "example.settings.json"

    @classmethod
    def _sanitize_profile_payload(
            cls,
            payload: Mapping[str, object],
    ) -> dict[str, object]:
        sanitized = LayeredConfigHelper.mapping_to_object_dict(payload)
        raw_common = sanitized.get("common")
        if not isinstance(raw_common, Mapping):
            return sanitized

        common = LayeredConfigHelper.mapping_to_object_dict(cast(Mapping[object, object], raw_common))
        for key in cls._PROFILE_IGNORED_COMMON_KEYS:
            common.pop(key, None)
        if common:
            sanitized["common"] = common
        else:
            sanitized.pop("common", None)
        return sanitized

    @classmethod
    def _preserve_explicit_profile_bools(
            cls,
            *,
            base_payload: Mapping[str, object],
            current_payload: Mapping[str, object],
            profile_override: Mapping[str, object],
    ) -> dict[str, object]:
        preserved = LayeredConfigHelper.mapping_to_object_dict(profile_override)
        for path in cls._PROFILE_EXPLICIT_BOOL_PATHS:
            if not cls._has_nested_mapping_value(base_payload, path):
                continue
            value = cls._nested_mapping_value(current_payload, path)
            if isinstance(value, bool):
                cls._set_nested_mapping_value(preserved, path, value)
        return preserved

    @classmethod
    def _preserve_explicit_project_bools(
            cls,
            *,
            current_payload: Mapping[str, object],
            project_override: Mapping[str, object],
    ) -> dict[str, object]:
        preserved = LayeredConfigHelper.mapping_to_object_dict(project_override)
        for path in cls._PROJECT_EXPLICIT_BOOL_PATHS:
            value = cls._nested_mapping_value(current_payload, path)
            if isinstance(value, bool):
                cls._set_nested_mapping_value(preserved, path, value)
        return preserved

    @staticmethod
    def _has_nested_mapping_value(
            payload: Mapping[str, object],
            path: tuple[str, ...],
    ) -> bool:
        return SettingsStore._nested_mapping_value(payload, path) is not None

    @staticmethod
    def _nested_mapping_value(
            payload: Mapping[str, object],
            path: tuple[str, ...],
    ) -> object | None:
        current: object = payload
        for segment in path:
            if not isinstance(current, Mapping) or segment not in current:
                return None
            current = cast(Mapping[str, object], current)[segment]
        return current

    @staticmethod
    def _set_nested_mapping_value(
            payload: dict[str, object],
            path: tuple[str, ...],
            value: object,
    ) -> None:
        current = payload
        for segment in path[:-1]:
            child = current.get(segment)
            if not isinstance(child, Mapping):
                child = {}
            normalized_child = LayeredConfigHelper.mapping_to_object_dict(
                cast(Mapping[object, object], child),
            )
            current[segment] = normalized_child
            current = normalized_child
        current[path[-1]] = value

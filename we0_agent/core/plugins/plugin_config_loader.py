from __future__ import annotations

from importlib import import_module
from pathlib import Path
from typing import Dict, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, TypeAdapter, field_validator, model_validator

from we0_agent.common.constants.constants import Constants
from we0_agent.core.config.layered_config import LayeredConfigHelper
from we0_agent.core.plugins.opencode_bridge import load_opencode_plugin
from we0_agent.core.plugins.types import Plugin
from we0_agent.core.project.instance import Instance


class PluginConfigEntry(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    enabled: bool = Field(default=True, description="Whether to enable this plugin")
    module: str | None = Field(
        default=None,
        description="Python import path in the form 'package.module:PluginClassOrFactory'",
    )
    entry: str | None = Field(
        default=None,
        description="Local JS/TS plugin entry path for an opencode-style runtime plugin",
    )
    export_name: str | None = Field(
        default=None,
        alias="export",
        description="Named export to load from the JS/TS plugin entry",
    )
    runtime: Literal["auto", "node", "bun"] = Field(
        default="auto",
        description="JavaScript runtime used to host the opencode bridge",
    )
    _base_dir: Path | None = PrivateAttr(default=None)

    @field_validator("module")
    @classmethod
    def _validate_module(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if ":" not in value:
            raise ValueError("module must use 'package.module:attribute' format")
        return value

    @model_validator(mode="after")
    def _validate_target(self) -> "PluginConfigEntry":
        if bool(self.module) == bool(self.entry):
            raise ValueError("exactly one of 'module' or 'entry' must be configured")
        return self

    def load(self) -> Plugin:
        if self.module:
            module_name, attr_name = self.module.split(":", 1)
            module = import_module(module_name)
            plugin = getattr(module, attr_name)
            if not callable(plugin):
                raise TypeError(f"Plugin target is not callable: {self.module}")
            return plugin

        assert self.entry is not None
        entry_path = Path(self.entry).expanduser()
        if not entry_path.is_absolute():
            if self._base_dir is None:
                raise ValueError(f"Relative plugin entry requires a config file base directory: {self.entry}")
            entry_path = (self._base_dir / entry_path).resolve()
        return load_opencode_plugin(
            entry_path,
            export_name=self.export_name,
            runtime=self.runtime,
        )


class PluginConfig(BaseModel):
    plugins: Dict[str, PluginConfigEntry] = Field(default_factory=dict)

    def get_enabled_plugins(self) -> Dict[str, PluginConfigEntry]:
        return {name: entry for name, entry in self.plugins.items() if entry.enabled}


class PluginConfigPatch(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    enabled: bool | None = Field(default=None, description="Whether to enable this plugin")
    module: str | None = Field(default=None)
    entry: str | None = Field(default=None)
    export_name: str | None = Field(default=None, alias="export")
    runtime: Literal["auto", "node", "bun"] | None = Field(default=None)
    _base_dir: Path | None = PrivateAttr(default=None)

    @field_validator("module")
    @classmethod
    def _validate_module(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if ":" not in value:
            raise ValueError("module must use 'package.module:attribute' format")
        return value

    @model_validator(mode="after")
    def _validate_override_target(self) -> "PluginConfigPatch":
        if self.module and self.entry:
            raise ValueError("plugin override cannot define both 'module' and 'entry'")
        return self

    def merge(self, base: PluginConfigEntry | None) -> PluginConfigEntry:
        if base is None:
            payload = self.model_dump(by_alias=True, exclude_unset=True, exclude_none=True)
            merged = PluginConfigEntry.model_validate(payload)
            merged._base_dir = self._base_dir
            return merged

        payload = base.model_dump(by_alias=True, exclude_none=True)
        override_payload = self.model_dump(by_alias=True, exclude_unset=True, exclude_none=True)
        payload.update(override_payload)

        if self.module is not None:
            payload.pop("entry", None)
            payload.pop("export", None)
        if self.entry is not None:
            payload.pop("module", None)

        merged = PluginConfigEntry.model_validate(payload)
        if self.entry is not None or self.module is not None:
            merged._base_dir = self._base_dir
        else:
            merged._base_dir = base._base_dir
        return merged


def get_plugin_config_loader() -> PluginConfig:
    paths = _config_paths()
    key = LayeredConfigHelper.cache_key(paths)
    cached = _PLUGIN_CONFIG_CACHE.get(key)
    if cached is not None:
        return cached
    config = PluginConfig()
    for path in paths:
        config = _merge_plugin_configs(config, _load_plugin_config(path))
    _PLUGIN_CONFIG_CACHE[key] = config
    return config


def clear_plugin_config_loader_cache() -> None:
    _PLUGIN_CONFIG_CACHE.clear()


def _current_project_cwd() -> str | None:
    try:
        return Instance.worktree()
    except LookupError:
        return None


def _config_paths() -> tuple[Path, ...]:
    return LayeredConfigHelper.settings_paths(
        cwd=_current_project_cwd(),
    )


def _load_plugin_config(path: Path) -> dict[str, PluginConfigPatch]:
    if not path.exists():
        return {}

    payload = LayeredConfigHelper.load_named_mapping(path, Constants.PathConstants.plugins_section_name)
    patches = _PLUGIN_PATCH_ADAPTER.validate_python(payload)
    for entry in patches.values():
        entry._base_dir = path.parent
    return patches


def _merge_plugin_configs(base: PluginConfig, override: dict[str, PluginConfigPatch]) -> PluginConfig:
    merged = {
        name: entry.model_copy(deep=True)
        for name, entry in base.plugins.items()
    }
    for name, patch in override.items():
        merged[name] = patch.merge(merged.get(name))
    return PluginConfig(plugins=merged)


_PLUGIN_CONFIG_CACHE: dict[str, PluginConfig] = {}
_PLUGIN_PATCH_ADAPTER = TypeAdapter(dict[str, PluginConfigPatch])

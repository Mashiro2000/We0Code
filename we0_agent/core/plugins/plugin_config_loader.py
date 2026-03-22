from __future__ import annotations

from importlib import import_module
from pathlib import Path
from typing import Dict, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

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


def get_plugin_config_loader() -> PluginConfig:
    paths = _config_paths()
    key = "::".join(str(path.expanduser()) for path in paths)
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
    return LayeredConfigHelper.config_paths(_current_project_cwd())


def _load_plugin_config(path: Path) -> PluginConfig:
    if not path.exists():
        return PluginConfig()

    config = PluginConfig.model_validate_json(path.read_text(encoding="utf-8"))
    for entry in config.plugins.values():
        entry._base_dir = path.parent
    return config


def _merge_plugin_configs(base: PluginConfig, override: PluginConfig) -> PluginConfig:
    merged = {
        name: entry.model_copy(deep=True)
        for name, entry in base.plugins.items()
    }
    for name, entry in override.plugins.items():
        copied = entry.model_copy(deep=True)
        copied._base_dir = entry._base_dir
        merged[name] = copied
    return PluginConfig(plugins=merged)


_PLUGIN_CONFIG_CACHE: dict[str, PluginConfig] = {}

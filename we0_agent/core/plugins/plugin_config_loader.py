from __future__ import annotations

from importlib import import_module
from pathlib import Path
from typing import Dict, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.plugins.opencode_bridge import load_opencode_plugin
from we0_agent.core.plugins.types import Plugin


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
    path = Path(SettingsStore.current().plugin_config or Constants.PathConstants.PluginConfig)
    key = str(path.resolve())
    cached = _PLUGIN_CONFIG_CACHE.get(key)
    if cached is not None:
        return cached
    if not path.exists():
        config = PluginConfig()
    else:
        config = PluginConfig.model_validate_json(path.read_text(encoding="utf-8"))
        base_dir = path.resolve().parent
        for entry in config.plugins.values():
            entry._base_dir = base_dir
    _PLUGIN_CONFIG_CACHE[key] = config
    return config


def clear_plugin_config_loader_cache() -> None:
    _PLUGIN_CONFIG_CACHE.clear()


_PLUGIN_CONFIG_CACHE: dict[str, PluginConfig] = {}

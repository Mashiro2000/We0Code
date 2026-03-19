from __future__ import annotations

from importlib import import_module
from pathlib import Path
from typing import Dict

from pydantic import BaseModel, Field, field_validator

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.plugins.types import Plugin


class PluginConfigEntry(BaseModel):
    enabled: bool = Field(default=True, description="Whether to enable this plugin")
    module: str = Field(description="Python import path in the form 'package.module:PluginClassOrFactory'")

    @field_validator("module")
    @classmethod
    def _validate_module(cls, value: str) -> str:
        if ":" not in value:
            raise ValueError("module must use 'package.module:attribute' format")
        return value

    def load(self) -> Plugin:
        module_name, attr_name = self.module.split(":", 1)
        module = import_module(module_name)
        plugin = getattr(module, attr_name)
        if not callable(plugin):
            raise TypeError(f"Plugin target is not callable: {self.module}")
        return plugin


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
    _PLUGIN_CONFIG_CACHE[key] = config
    return config


def clear_plugin_config_loader_cache() -> None:
    _PLUGIN_CONFIG_CACHE.clear()


_PLUGIN_CONFIG_CACHE: dict[str, PluginConfig] = {}

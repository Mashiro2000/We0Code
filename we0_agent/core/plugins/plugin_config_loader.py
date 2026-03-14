from __future__ import annotations

from functools import lru_cache
from importlib import import_module
from pathlib import Path
from typing import Dict, Callable

from pydantic import BaseModel, Field, field_validator

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import get_settings

settings = get_settings()


class PluginConfigEntry(BaseModel):
    enabled: bool = Field(default=True, description="Whether to enable this plugin")
    module: str = Field(description="Python import path in the form 'package.module:PluginClassOrFactory'")

    @field_validator("module")
    @classmethod
    def _validate_module(cls, value: str) -> str:
        if ":" not in value:
            raise ValueError("module must use 'package.module:attribute' format")
        return value

    def load(self) -> type[Callable]:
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


@lru_cache(maxsize=1)
def get_plugin_config_loader() -> PluginConfig:
    config_path = (settings.plugin_config if settings else None) or Constants.PathConstants.PluginConfig
    path = Path(config_path)
    if not path.exists():
        return PluginConfig()
    return PluginConfig.model_validate_json(path.read_text(encoding="utf-8"))

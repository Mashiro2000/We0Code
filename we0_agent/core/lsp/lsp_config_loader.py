"""LSP runtime config loader for the ``lsp_servers`` section in layered settings.json."""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Dict, List, Optional, Any, Literal, cast

from pydantic import BaseModel, Field, model_validator

from we0_agent.common.constants.constants import Constants
from we0_agent.core.config.layered_config import LayeredConfigHelper
from we0_agent.core.lsp.builtin_registry import BuiltinLSPRegistry


class LSPServerConfig(BaseModel):
    """
    LSP 服务器配置
    """

    enabled: bool = Field(
        default=True,
        description="Whether to enable this server"
    )

    command: Optional[List[str]] = Field(
        default=None,
        description="Command to start the LSP server (e.g., ['pyright-langserver', '--stdio'])"
    )

    extensions: Optional[List[str]] = Field(
        default=None,
        description="File extensions this server handles (e.g., ['.py', '.pyi']). Required for custom servers."
    )

    env: Optional[Dict[str, str]] = Field(
        default=None,
        description="Environment variables to set when starting the server"
    )

    initialization: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Initialization options to send to the LSP server"
    )


class LSPConfig(BaseModel):
    """
    LSP 配置
    """

    lsp: Literal[False] | Dict[str, LSPServerConfig] | None = Field(
        default=None,
        description="LSP configuration. Can be false to disable all LSPs, or a dictionary of server configs."
    )

    @model_validator(mode='after')
    def validate_custom_servers(self) -> 'LSPConfig':
        """
        验证自定义 LSP 服务器必须有 extensions

        """
        if self.lsp is None or self.lsp is False:
            return self

        builtin_server_ids = BuiltinLSPRegistry.ids()

        for server_id, config in self.lsp.items():
            if not config.enabled:
                continue

            if server_id in builtin_server_ids and config.command is None:
                continue

            if config.command is None:
                raise ValueError(
                    f"LSP server '{server_id}' must define 'command' unless it is a builtin server."
                )

            if server_id not in builtin_server_ids and not config.extensions:
                raise ValueError(
                    f"For custom LSP server '{server_id}', 'extensions' array is required."
                )

        return self

    def is_disabled(self) -> bool:
        """检查是否禁用了所有 LSP"""
        return self.lsp is False

    def get_server_config(self, server_id: str) -> Optional[LSPServerConfig]:
        """获取指定服务器的配置"""
        if self.lsp is None or self.lsp is False:
            return None

        return self.lsp.get(server_id)

    def is_server_disabled(self, server_id: str) -> bool:
        """检查指定服务器是否被禁用"""
        config = self.get_server_config(server_id)

        if config is None:
            return False

        return not config.enabled

    def get_enabled_servers(self) -> Dict[str, LSPServerConfig]:
        """获取所有启用的服务器配置"""
        if self.lsp is None or self.lsp is False:
            return {}

        result = {}
        for server_id, config in self.lsp.items():
            if config.enabled:
                result[server_id] = config

        return result

    @classmethod
    def from_dict(cls, config: Dict[str, Any]) -> 'LSPConfig':
        """
        从字典创建配置

        Args:
            config: 配置字典

        Returns:
            LSPConfig 实例
        """
        return cls.model_validate(config)

    @classmethod
    def from_payload(cls, payload: Any) -> 'LSPConfig':
        return cls.model_validate({"lsp": payload})


class LSPRuntimeConfigLoader:
    _CACHE: dict[str, LSPConfig] = {}

    @staticmethod
    async def get() -> LSPConfig:
        paths = LSPRuntimeConfigLoader._config_paths()
        key = LayeredConfigHelper.cache_key(paths)
        cached = LSPRuntimeConfigLoader._CACHE.get(key)
        if cached is not None:
            return cached

        lsp_section: Any = None
        for path in paths:
            lsp_section = LSPRuntimeConfigLoader._merge_sections(
                lsp_section,
                LSPRuntimeConfigLoader._load_payload(path),
            )

        config = LSPConfig.from_payload(lsp_section)
        LSPRuntimeConfigLoader._CACHE[key] = config
        return config

    @staticmethod
    def clear_cache() -> None:
        LSPRuntimeConfigLoader._CACHE.clear()

    @staticmethod
    def _config_paths() -> tuple[Path, ...]:
        return LayeredConfigHelper.settings_paths()

    @staticmethod
    def _merge_sections(base: Any, override: Any) -> Any:
        if override is None:
            return deepcopy(base)
        if base is None or base is False or override is False:
            return deepcopy(override)
        if not isinstance(base, Mapping) or not isinstance(override, Mapping):
            return deepcopy(override)

        merged = LayeredConfigHelper.mapping_to_object_dict(base)
        for server_id, override_config in override.items():
            if (
                    server_id in merged
                    and isinstance(merged[server_id], Mapping)
                    and isinstance(override_config, Mapping)
            ):
                merged[server_id] = LSPRuntimeConfigLoader._merge_server_dicts(
                    LayeredConfigHelper.mapping_to_object_dict(cast(Mapping[Any, Any], merged[server_id])),
                    LayeredConfigHelper.mapping_to_object_dict(override_config),
                )
            else:
                merged[server_id] = deepcopy(override_config)
        return merged

    @staticmethod
    def _merge_server_dicts(base: dict[str, object], override: dict[str, object]) -> dict[str, object]:
        if LSPRuntimeConfigLoader._is_disabled_marker(base) or LSPRuntimeConfigLoader._is_disabled_marker(override):
            return deepcopy(override)
        return LayeredConfigHelper.deep_merge_mapping(base, override)

    @staticmethod
    def _is_disabled_marker(value: Mapping[str, object]) -> bool:
        return set(value.keys()) == {"enabled"} and value.get("enabled") is False

    @staticmethod
    def _load_payload(path: Path) -> Any:
        return LayeredConfigHelper.load_named_section(path, Constants.PathConstants.lsp_servers_section_name)


async def get_lsp_config_loader() -> LSPConfig:
    """
    从 layered settings.json 的 lsp_servers section 加载 LSP 配置。
    """
    return await LSPRuntimeConfigLoader.get()


def clear_lsp_config_loader_cache() -> None:
    LSPRuntimeConfigLoader.clear_cache()

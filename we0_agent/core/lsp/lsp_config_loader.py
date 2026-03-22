"""
LSP 配置加载器

负责加载和验证 LSP 服务器配置
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Dict, List, Optional, Union, Any, Literal, cast

import aiofiles
from pydantic import BaseModel, Field, model_validator

from we0_agent.core.config.layered_config import LayeredConfigHelper


class DisabledLSPServerConfig(BaseModel):
    """
    禁用的 LSP 服务器配置
    """

    disabled: Literal[True] = Field(
        description="Must be true to disable the server"
    )


class EnabledLSPServerConfig(BaseModel):
    """
    启用的 LSP 服务器配置
    """

    command: List[str] = Field(
        description="Command to start the LSP server (e.g., ['pyright-langserver', '--stdio'])"
    )

    extensions: Optional[List[str]] = Field(
        default=None,
        description="File extensions this server handles (e.g., ['.py', '.pyi']). Required for custom servers."
    )

    disabled: Optional[bool] = Field(
        default=None,
        description="Whether to disable this server"
    )

    env: Optional[Dict[str, str]] = Field(
        default=None,
        description="Environment variables to set when starting the server"
    )

    initialization: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Initialization options to send to the LSP server"
    )


# Union 类型：要么是禁用配置，要么是启用配置
LSPServerConfig = Union[DisabledLSPServerConfig, EnabledLSPServerConfig]


class LSPConfig(BaseModel):
    """
    LSP 配置
    """

    lsp: Union[Literal[False], Dict[str, LSPServerConfig], None] = Field(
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

        # 内置服务器 ID 列表
        builtin_server_ids = {"pyright"}

        for server_id, config in self.lsp.items():
            # 如果是禁用配置，跳过
            if isinstance(config, DisabledLSPServerConfig):
                continue

            # 如果是启用配置
            if isinstance(config, EnabledLSPServerConfig):
                # 如果明确设置了 disabled=true，跳过
                if config.disabled is True:
                    continue

                # 如果是内置服务器，跳过
                if server_id in builtin_server_ids:
                    continue

                # 自定义服务器必须有 extensions
                if not config.extensions:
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

        if isinstance(config, DisabledLSPServerConfig):
            return True

        if isinstance(config, EnabledLSPServerConfig):
            return config.disabled is True

        return False

    def get_enabled_servers(self) -> Dict[str, EnabledLSPServerConfig]:
        """获取所有启用的服务器配置"""
        if self.lsp is None or self.lsp is False:
            return {}

        result = {}
        for server_id, config in self.lsp.items():
            if isinstance(config, EnabledLSPServerConfig):
                if config.disabled is not True:
                    result[server_id] = config

        return result

    @classmethod
    async def from_file(cls, file_path: Path) -> 'LSPConfig':
        """
        异步加载配置文件

        Args:
            file_path: 配置文件路径

        Returns:
            LSPConfig 实例
        """
        if not file_path.exists():
            # 如果配置文件不存在，返回空配置
            return cls(lsp=None)

        # 异步读取文件内容
        async with aiofiles.open(file_path, 'r', encoding='utf-8') as f:
            content = await f.read()

        content = content.strip()
        if not content:
            # 空文件，返回空配置
            return cls(lsp=None)

        # 使用 Pydantic 的 model_validate_json 进行验证和实例化
        return cls.model_validate_json(content)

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


class LSPRuntimeConfigLoader:
    _CACHE: dict[str, LSPConfig] = {}

    @staticmethod
    async def get() -> LSPConfig:
        paths = LayeredConfigHelper.config_paths()
        key = LayeredConfigHelper.cache_key(paths)
        cached = LSPRuntimeConfigLoader._CACHE.get(key)
        if cached is not None:
            return cached

        lsp_section: Any = None
        for path in paths:
            lsp_section = LSPRuntimeConfigLoader._merge_sections(
                lsp_section,
                LayeredConfigHelper.load_named_section(path, "lsp"),
            )

        config = LSPConfig.from_dict({"lsp": lsp_section})
        LSPRuntimeConfigLoader._CACHE[key] = config
        return config

    @staticmethod
    def clear_cache() -> None:
        LSPRuntimeConfigLoader._CACHE.clear()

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
        return set(value.keys()) == {"disabled"} and value.get("disabled") is True


async def get_lsp_config_loader() -> LSPConfig:
    """
    从 layered config.json 加载 LSP 配置
    """
    return await LSPRuntimeConfigLoader.get()


def clear_lsp_config_loader_cache() -> None:
    LSPRuntimeConfigLoader.clear_cache()

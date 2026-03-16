"""
LSP 配置加载器

负责加载和验证 LSP 服务器配置
"""
from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Union, Any, Literal

import aiofiles
from pydantic import BaseModel, Field, model_validator

from we0_agent.common.settings.settings import SettingsStore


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


async def get_lsp_config_loader() -> LSPConfig:
    """
    异步加载 LSP 配置

    从 Constants.PathConstants.LspConfig 指定的文件加载配置
    """
    file = Path(SettingsStore.current().lsp_server_config)
    key = str(file.resolve())
    cached = _LSP_CONFIG_CACHE.get(key)
    if cached is not None:
        return cached
    lsp_config_loader: LSPConfig = await LSPConfig.from_file(file)
    _LSP_CONFIG_CACHE[key] = lsp_config_loader
    return lsp_config_loader


def clear_lsp_config_loader_cache() -> None:
    _LSP_CONFIG_CACHE.clear()


_LSP_CONFIG_CACHE: dict[str, LSPConfig] = {}

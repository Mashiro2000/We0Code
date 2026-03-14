from __future__ import annotations

import os
from functools import lru_cache
from typing import Type, Tuple, Optional

from pydantic import Field, BaseModel
from pydantic_settings import (
    PydanticBaseSettingsSource,
    BaseSettings,
    YamlConfigSettingsSource,
    SettingsConfigDict,
)

from we0_agent.common.constants.constants import Constants


class EnvSettings(BaseSettings):
    environment: str = Field(default="development", validation_alias="ENVIRONMENT")

    @property
    def yaml_path(self) -> str:
        return Constants.PathConstants.get_yaml_path(self.environment)


_env_settings = EnvSettings()




class LspSettings(BaseModel):
    config: str = Field(default=Constants.PathConstants.LspConfig)


class McpSettings(BaseModel):
    config: str = Field(default=Constants.PathConstants.McpConfig)


class We0ServerSettings(BaseModel):
    skip_ask: bool = Field(default=True)
    enable_skills: bool = Field(default=True)
    workdir: Optional[str] = Field(default_factory=os.getcwd)
    lsp_server_config: Optional[str] = Field(default=Constants.PathConstants.LspConfig)
    mcp_server_config: Optional[str] = Field(default=Constants.PathConstants.McpConfig)
    plugin_config: Optional[str] = Field(default=Constants.PathConstants.PluginConfig)
    skills_path: Optional[str] = Field(default=Constants.PathConstants.SkillsPath)
    lsp_disable_download: Optional[bool] = Field(default=False)
    lsp_experimental_ty: Optional[bool] = Field(default=False)


class AppSettings(BaseSettings):
    we0_server: We0ServerSettings | None = Field(default=None)

    model_config = SettingsConfigDict(
        env_nested_delimiter='__',
        extra="ignore"
    )

    @classmethod
    def settings_customise_sources(
            cls,
            settings_cls: Type[BaseSettings],
            init_settings: PydanticBaseSettingsSource,
            env_settings: PydanticBaseSettingsSource,
            dotenv_settings: PydanticBaseSettingsSource,
            file_secret_settings: PydanticBaseSettingsSource,
    ) -> Tuple[PydanticBaseSettingsSource, ...]:
        return (
            init_settings,
            env_settings,
            YamlConfigSettingsSource(
                settings_cls,
                yaml_file=_env_settings.yaml_path,
                yaml_file_encoding="utf-8",
            ),
            dotenv_settings,
            file_secret_settings,
        )


@lru_cache()
def get_settings() -> We0ServerSettings:
    app_settings = AppSettings()
    return app_settings.we0_server or We0ServerSettings()

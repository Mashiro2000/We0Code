from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, PrivateAttr, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from we0_agent.common.constants.constants import Constants
from we0_agent.core.im.config import IMRoutingConfig, TelegramIMAppConfig


class ModelRefSettings(BaseModel):
    provider_id: str | None = None
    model_id: str | None = None


class ChatTierSettings(BaseModel):
    fast: ModelRefSettings = Field(default_factory=ModelRefSettings)
    pro: ModelRefSettings = Field(default_factory=ModelRefSettings)
    max: ModelRefSettings = Field(default_factory=ModelRefSettings)


class ChatReasoningSettings(BaseModel):
    enabled: bool = False
    budget_tokens: int = Field(default=2048, ge=128)
    reasoning_effort: Literal["none", "minimal", "low", "medium", "high", "xhigh", "default"] | None = None
    verbosity: Literal["low", "medium", "high"] | None = None


class EmbeddingSettings(BaseModel):
    provider_id: str | None = "openai"
    model_id: str = "text-embedding-3-small"
    dimensions: int = 1536
    api_key: SecretStr | None = None
    api_base: str | None = None


class MemorySettings(BaseModel):
    """1:1 with Alma settings.memory."""
    enabled: bool = False
    auto_summarize: bool = True
    auto_retrieve: bool = True
    max_retrieved_memories: int = 5
    similarity_threshold: float = 0.1
    query_rewriting: bool = True


class ChatSettings(BaseModel):
    default: ModelRefSettings = Field(default_factory=ModelRefSettings)
    tiers: ChatTierSettings = Field(default_factory=ChatTierSettings)
    on_missing: Literal["fallback", "error"] = "fallback"
    reasoning: ChatReasoningSettings = Field(default_factory=ChatReasoningSettings)


class PathSettings(BaseModel):
    workdir: str | None = None
    lsp_server_config: str | None = None
    mcp_server_config: str | None = None
    plugin_config: str | None = None
    skills_path: str | None = None


class LspSettings(BaseModel):
    disable_download: bool = False
    experimental_ty: bool = False


class HeartbeatGroupPatrolSettings(BaseModel):
    enabled: bool = True
    cooldown_minutes: int = 30
    quiet_minutes: int = 5  # Alma L22780
    max_groups_per_tick: int = 3


class HeartbeatSettings(BaseModel):
    """1:1 with Alma's heartbeat config (Bp, L22783)."""
    enabled: bool = False
    interval_minutes: int = 30
    active_hours_start: int = 8
    active_hours_end: int = 23
    timezone: str | None = None
    base_emotion_refresh_hours: int = 3
    model: str | None = None  # override model for heartbeat; None = auto (tool model)
    prompt: str | None = None  # override base prompt; None = default
    target_chat_id: str | None = None  # Telegram chat ID for alert notifications
    task_review_enabled: bool = False
    group_patrol: HeartbeatGroupPatrolSettings = Field(default_factory=HeartbeatGroupPatrolSettings)


class AgentSettings(BaseModel):
    default_agent: str | None = "build"


class RuntimeExperimentalSettings(BaseModel):
    continue_loop_on_deny: bool = True


class RuntimeCompactionSettings(BaseModel):
    auto: bool = True
    prune: bool = True
    reserved: float | None = None


class RuntimeSettings(BaseModel):
    snapshot: bool = True
    prompt_suggestions: bool = True
    experimental: RuntimeExperimentalSettings = Field(default_factory=RuntimeExperimentalSettings)
    compaction: RuntimeCompactionSettings = Field(default_factory=RuntimeCompactionSettings)


class WebSettings(BaseModel):
    jina_api_key: str = ""


class IMSettings(BaseModel):
    routing: IMRoutingConfig = Field(default_factory=IMRoutingConfig)
    telegram: TelegramIMAppConfig = Field(
        default_factory=lambda: TelegramIMAppConfig(
            enabled=False,
            bot_token=SecretStr(""),
            project_dir="",
            session_id=None,
            session_title="Telegram",
            drop_pending_updates=True,
            bindings=[],
        )
    )


def resolve_project_path(raw: str | None, *, project_root: Path, fallback: str) -> str:
    value = (raw or "").strip()
    if not value:
        return fallback
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = project_root / path
    return str(path.resolve())


class ProjectSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    chat: ChatSettings = Field(default_factory=ChatSettings)
    embedding: EmbeddingSettings = Field(default_factory=EmbeddingSettings)
    memory: MemorySettings = Field(default_factory=MemorySettings)
    paths: PathSettings = Field(default_factory=PathSettings)
    lsp: LspSettings = Field(default_factory=LspSettings)
    agent: AgentSettings = Field(default_factory=AgentSettings)
    runtime: RuntimeSettings = Field(default_factory=RuntimeSettings)
    web: WebSettings = Field(default_factory=WebSettings)
    im: IMSettings = Field(default_factory=IMSettings)
    heartbeat: HeartbeatSettings = Field(default_factory=HeartbeatSettings)

    _project_root: Path = PrivateAttr(default=Path("."))
    _settings_path: Path = PrivateAttr(default=Path("settings.json"))

    def bind_paths(self, *, project_root: Path, settings_path: Path) -> ProjectSettings:
        self._project_root = project_root.resolve()
        self._settings_path = settings_path.resolve()
        return self

    @property
    def project_root(self) -> str:
        return str(self._project_root)

    @property
    def settings_path(self) -> str:
        return str(self._settings_path)

    @property
    def workdir(self) -> str:
        return resolve_project_path(
            self.paths.workdir,
            project_root=self._project_root,
            fallback=str(self._project_root)
        )

    @property
    def lsp_server_config(self) -> str:
        return resolve_project_path(
            self.paths.lsp_server_config,
            project_root=self._project_root,
            fallback=Constants.PathConstants.LspConfig
        )

    @property
    def mcp_server_config(self) -> str:
        return resolve_project_path(
            self.paths.mcp_server_config,
            project_root=self._project_root,
            fallback=Constants.PathConstants.McpConfig)

    @property
    def plugin_config(self) -> str:
        return resolve_project_path(
            self.paths.plugin_config,
            project_root=self._project_root,
            fallback=Constants.PathConstants.PluginConfig
        )

    @property
    def skills_path(self) -> str:
        return resolve_project_path(
            self.paths.skills_path,
            project_root=self._project_root,
            fallback=Constants.PathConstants.SkillsPath
        )

    @property
    def lsp_disable_download(self) -> bool:
        return self.lsp.disable_download

    @property
    def lsp_experimental_ty(self) -> bool:
        return self.lsp.experimental_ty

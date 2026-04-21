from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, RootModel, SecretStr, model_validator

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.permission import PermissionName, PermissionRule, Ruleset
from we0_agent.common.settings.ui_theme import ThemeSetting
from we0_agent.core.we0.im.config import IMRoutingConfig


class ModelRef(BaseModel):
    provider: str
    model: str


class ChatTierSettings(BaseModel):
    fast: ModelRef | None = None
    pro: ModelRef | None = None
    max: ModelRef | None = None


class ChatReasoningSettings(BaseModel):
    enabled: bool = False
    budget_tokens: int = Field(default=2048, ge=128)
    reasoning_effort: Literal["none", "minimal", "low", "medium", "high", "xhigh", "default"] | None = None
    verbosity: Literal["low", "medium", "high"] | None = None


class ChatSettings(BaseModel):
    default: ModelRef | None = None
    tiers: ChatTierSettings = Field(default_factory=ChatTierSettings)
    on_missing: Literal["fallback", "error"] = "error"
    reasoning: ChatReasoningSettings = Field(default_factory=ChatReasoningSettings)


class EmbeddingSettings(BaseModel):
    provider_id: str | None = "openai"
    model_id: str = "text-embedding-3-small"
    dimensions: int = 1536
    api_key: SecretStr | None = None
    api_base: str | None = None


class SpeechSettings(BaseModel):
    model: str | None = "tts-1-hd"
    voice: str = "alloy"


class MemorySettings(BaseModel):
    """IM-mode semantic memory (SQLite + vec0 embeddings)."""

    enabled: bool = False
    auto_summarize: bool = True
    auto_retrieve: bool = True
    max_retrieved_memories: int = 5
    similarity_threshold: float = 0.1
    query_rewriting: bool = True


class AutoMemorySettings(BaseModel):
    """CC-style file-based auto-memory for TUI/ACP mode."""

    enabled: bool = False
    extract_mode: bool = False
    auto_dream: bool = False
    dream_min_hours: int = 4
    dream_min_sessions: int = 3


class PathSettings(BaseModel):
    workdir: str | None = None


class SkillModeSettings(BaseModel):
    disable: list[str] = Field(default_factory=list)


def _default_code_skill_disable_list() -> list[str]:
    return [
        "browser",
        "coding-agent",
        "discord",
        "music-gen",
        "plan-mode",
        "reactions",
        "scheduler",
        "self-management",
        "skill-hub",
        "skill-search",
        "thread-management",
        "video-reader",
        "voice",
        "xiaohongshu-cli",
    ]


def _default_we0_skill_disable_list() -> list[str]:
    return [
        "browser",
        "coding-agent",
        "discord",
        "file-manager",
        "music-listener",
        "notebook",
        "plan-mode",
        "reactions",
        "scheduler",
        "self-management",
        "send-file",
        "skill-creator",
        "skill-hub",
        "skill-search",
        "system-info",
        "telegram",
        "thread-management",
        "todo",
        "twitter-media",
        "voice",
        "web-fetch",
        "web-search",
        "xiaohongshu-cli",
    ]


PermissionActionConfig = Literal["ask", "allow", "deny"]
PermissionPatternConfig = dict[str, PermissionActionConfig]
PermissionRuleConfig = PermissionActionConfig | PermissionPatternConfig


def _expand_permission_pattern(pattern: str) -> str:
    home = os.path.expanduser("~")
    if pattern.startswith("~/"):
        return home + pattern[1:]
    if pattern == "~":
        return home
    if pattern.startswith("$HOME/"):
        return home + pattern[5:]
    if pattern.startswith("$HOME"):
        return home + pattern[5:]
    return pattern


class PermissionSettings(RootModel[dict[str, PermissionRuleConfig]]):
    @model_validator(mode="before")
    @classmethod
    def _validate_root(cls, value: object) -> dict[str, PermissionRuleConfig]:
        if isinstance(value, PermissionSettings):
            return dict(value.root)
        if value is None:
            return {}
        if not isinstance(value, Mapping):
            raise ValueError("permission must be a mapping")

        normalized: dict[str, PermissionRuleConfig] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("permission keys must be strings")
            normalized[key] = cls._validate_rule_value(item)
        return normalized

    @staticmethod
    def _validate_rule_value(value: object) -> PermissionRuleConfig:
        if isinstance(value, str):
            if value not in {"ask", "allow", "deny"}:
                raise ValueError("permission actions must be ask, allow, or deny")
            return cast(PermissionActionConfig, value)
        if not isinstance(value, Mapping):
            raise ValueError("permission rules must be a string or mapping")

        nested: PermissionPatternConfig = {}
        for pattern, action in value.items():
            if not isinstance(pattern, str):
                raise ValueError("permission patterns must be strings")
            if not isinstance(action, str) or action not in {"ask", "allow", "deny"}:
                raise ValueError("permission actions must be ask, allow, or deny")
            nested[pattern] = cast(PermissionActionConfig, action)
        return nested

    @staticmethod
    def defaults() -> PermissionSettings:
        return PermissionSettings.model_validate({
            Constants.PermissionNames.ALL: "ask",
            Constants.PermissionNames.READ: "ask",
            Constants.PermissionNames.GLOB: "ask",
            Constants.PermissionNames.GREP: "ask",
            Constants.PermissionNames.BASH: "ask",
            Constants.PermissionNames.WRITE: "ask",
            Constants.PermissionNames.EDIT: "ask",
        })

    def as_mapping(self) -> dict[str, PermissionRuleConfig]:
        return dict(self.root)

    def to_ruleset(self) -> Ruleset:
        rules: Ruleset = []
        for raw_permission, raw_value in self.root.items():
            permission_name = Constants.ToolPermissionMap.canonical_permission_name(raw_permission)
            if permission_name not in Constants.ToolPermissionMap.PERMISSION_VALUES:
                continue
            typed_permission = cast(PermissionName, permission_name)
            if isinstance(raw_value, str):
                rules.append(PermissionRule(permission=typed_permission, pattern="*", action=raw_value))
                continue
            for pattern, action in raw_value.items():
                rules.append(
                    PermissionRule(
                        permission=typed_permission,
                        pattern=_expand_permission_pattern(pattern),
                        action=action,
                    )
                )
        return rules

    @staticmethod
    def from_ruleset(ruleset: Ruleset) -> PermissionSettings:
        buckets: dict[str, dict[str, PermissionActionConfig]] = {}
        order: list[str] = []

        for rule in ruleset:
            permission_name = Constants.ToolPermissionMap.canonical_permission_name(rule.permission)
            if permission_name not in buckets:
                buckets[permission_name] = {}
                order.append(permission_name)
            buckets[permission_name][rule.pattern] = rule.action

        payload: dict[str, PermissionRuleConfig] = {}
        for permission_name in order:
            pattern_actions = buckets[permission_name]
            if len(pattern_actions) == 1 and "*" in pattern_actions:
                payload[permission_name] = pattern_actions["*"]
            else:
                payload[permission_name] = dict(pattern_actions)
        return PermissionSettings.model_validate(payload)


class LspSettings(BaseModel):
    disable_download: bool = False
    experimental_ty: bool = False


class HeartbeatGroupPatrolSettings(BaseModel):
    enabled: bool = True
    cooldown_minutes: int = 30
    quiet_minutes: int = 5
    max_groups_per_tick: int = 3


class HeartbeatSettings(BaseModel):
    enabled: bool = False
    interval_minutes: int = 30
    active_hours_start: int = 8
    active_hours_end: int = 23
    timezone: str | None = None
    base_emotion_refresh_hours: int = 3
    model: str | None = None
    prompt: str | None = None
    target_chat_id: str | None = None
    group_patrol: HeartbeatGroupPatrolSettings = Field(default_factory=HeartbeatGroupPatrolSettings)


class AgentSettings(BaseModel):
    default_agent: str | None = "build"


class RuntimeExperimentalSettings(BaseModel):
    continue_loop_on_deny: bool = True


class RuntimeMicrocompactSettings(BaseModel):
    enabled: bool = True
    gap_threshold_minutes: int = 60
    keep_recent: int = 5


class RuntimeCompactionSettings(BaseModel):
    auto: bool = True
    prune: bool = True
    reserved: float | None = None
    auto_buffer_tokens: int = 13_000
    microcompact: RuntimeMicrocompactSettings = Field(default_factory=RuntimeMicrocompactSettings)


class CodeRuntimeSettings(BaseModel):
    snapshot: bool = True
    prompt_suggestions: bool = True
    experimental: RuntimeExperimentalSettings = Field(default_factory=RuntimeExperimentalSettings)
    compaction: RuntimeCompactionSettings = Field(default_factory=RuntimeCompactionSettings)


class ACPSettings(BaseModel):
    permission_mode: Literal["ask", "allow_once", "bypass", "reject"] = "ask"
    reasoning_visibility: Literal["show", "hide"] = "show"
    usage_updates: Literal["on", "off"] = "on"


class ToolModelSettings(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    model: str | None = None


class JinaServiceSettings(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    api_key: str = Field(default="", alias="apiKey")


class ServicesSettings(BaseModel):
    jina: JinaServiceSettings = Field(default_factory=JinaServiceSettings)


class ChannelsSettings(BaseModel):
    routing: IMRoutingConfig = Field(default_factory=IMRoutingConfig)


class CommonSettings(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    language: str = Field(default="English")
    theme: ThemeSetting = "dark"
    syntax_highlighting_disabled: bool = False
    chat: ChatSettings = Field(default_factory=ChatSettings)
    permission: PermissionSettings = Field(default_factory=PermissionSettings.defaults)
    tool_model: ToolModelSettings = Field(default_factory=ToolModelSettings, alias="toolModel")
    services: ServicesSettings = Field(default_factory=ServicesSettings)
    providers: dict[str, object] = Field(default_factory=dict)
    mcp_servers: dict[str, object] = Field(default_factory=dict, alias="mcpServers")
    lsp_servers: dict[str, object] | Literal[False] = Field(default_factory=dict, alias="lspServers")
    plugins: dict[str, object] = Field(default_factory=dict)


class CodeSettings(BaseModel):
    memory: AutoMemorySettings = Field(default_factory=AutoMemorySettings)
    paths: PathSettings = Field(default_factory=PathSettings)
    lsp: LspSettings = Field(default_factory=LspSettings)
    agent: AgentSettings = Field(default_factory=AgentSettings)
    runtime: CodeRuntimeSettings = Field(default_factory=CodeRuntimeSettings)
    acp: ACPSettings = Field(default_factory=ACPSettings)
    skills: SkillModeSettings = Field(
        default_factory=lambda: SkillModeSettings(disable=_default_code_skill_disable_list())
    )


class We0Settings(BaseModel):
    embedding: EmbeddingSettings = Field(default_factory=EmbeddingSettings)
    speech: SpeechSettings = Field(default_factory=SpeechSettings)
    memory: MemorySettings = Field(default_factory=MemorySettings)
    channels: ChannelsSettings = Field(default_factory=ChannelsSettings)
    heartbeat: HeartbeatSettings = Field(default_factory=HeartbeatSettings)
    skills: SkillModeSettings = Field(
        default_factory=lambda: SkillModeSettings(disable=_default_we0_skill_disable_list())
    )


def resolve_project_path(raw: str | None, *, project_root: Path, fallback: str) -> str:
    value = (raw or "").strip()
    if not value:
        return fallback
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = project_root / path
    return str(path.resolve())


class ProjectSettings(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    common: CommonSettings = Field(default_factory=CommonSettings)
    code: CodeSettings = Field(default_factory=CodeSettings)
    we0: We0Settings = Field(default_factory=We0Settings)

    _project_root: Path = PrivateAttr(default=Path("."))
    _config_path: Path = PrivateAttr(default=Path("settings.json"))
    _baseline_payload: dict[str, object] = PrivateAttr(default_factory=dict)
    _project_payload: dict[str, object] = PrivateAttr(default_factory=dict)

    def bind_runtime_state(
        self,
        *,
        project_root: Path,
        config_path: Path,
        baseline_payload: Mapping[str, object] | None = None,
        project_payload: Mapping[str, object] | None = None,
    ) -> ProjectSettings:
        self._project_root = project_root.resolve()
        self._config_path = config_path.resolve()
        self._baseline_payload = _mapping_copy(baseline_payload)
        self._project_payload = _mapping_copy(project_payload)
        return self

    @property
    def project_root(self) -> str:
        return str(self._project_root)

    @property
    def config_path(self) -> str:
        return str(self._config_path)

    @property
    def baseline_payload(self) -> dict[str, object]:
        return dict(self._baseline_payload)

    @property
    def project_payload(self) -> dict[str, object]:
        return dict(self._project_payload)

    @property
    def workdir(self) -> str:
        return resolve_project_path(
            self.code.paths.workdir,
            project_root=self._project_root,
            fallback=str(self._project_root),
        )

    @property
    def permission_rules(self) -> Ruleset:
        return self.common.permission.to_ruleset()

    @property
    def lsp_disable_download(self) -> bool:
        return self.code.lsp.disable_download

    @property
    def lsp_experimental_ty(self) -> bool:
        return self.code.lsp.experimental_ty


def _mapping_copy(value: Mapping[str, object] | None) -> dict[str, object]:
    if value is None:
        return {}
    return {str(key): item for key, item in value.items()}

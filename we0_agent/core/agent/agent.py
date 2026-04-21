"""
Agent namespace
"""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar, List, Literal

from loguru import logger
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator

from we0_agent.common.constants.constants import Constants as _C
from we0_agent.common.domain.entities.permission import Ruleset
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.permission.permission import PermissionNext
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.prompt_registry import prompts as _prompts
from we0_agent.core.utils.markdown_frontmatter import (
    MarkdownFrontmatterDocument,
    MarkdownFrontmatterParser,
)

_RULESET_ADAPTER = TypeAdapter(Ruleset)

# ---------------------------------------------------------------------------
# Prompt 常量 — 从 PromptRegistry 获取
# ---------------------------------------------------------------------------

_PROMPT_TITLE = _prompts.get(_C.PromptKeys.AGENT_TITLE)
_PROMPT_SUMMARY = _prompts.get(_C.PromptKeys.AGENT_SUMMARY)
_PROMPT_EXPLORE = _prompts.get(_C.PromptKeys.AGENT_EXPLORE)
_PROMPT_URL_ANALYZER = _prompts.get(_C.PromptKeys.AGENT_URL_ANALYZER)
_PROMPT_COMPACTION = _prompts.get(_C.PromptKeys.AGENT_COMPACTION)

AgentModeName = Literal["subagent", "primary", "all"]


class AgentModel(BaseModel):
    model_id: str
    provider_id: str


class AgentInfo(BaseModel):
    name: str
    description: str | None = None
    mode: AgentModeName
    native: bool | None = None
    hidden: bool | None = None
    top_p: float | None = Field(default=None, alias="topP")
    temperature: float | None = None
    color: str | None = None
    permission: Ruleset | None = None
    model: AgentModel | None = None
    variant: str | None = None
    prompt: str | None = None
    tools: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    options: dict[str, Any] = Field(default_factory=dict)
    steps: int | None = Field(default=None, gt=0)

    model_config = ConfigDict(populate_by_name=True)


class MarkdownAgentSpec(BaseModel):
    name: str
    disable: bool = False
    description: str | None = None
    mode: AgentModeName | None = None
    hidden: bool | None = None
    topP: float | None = None
    temperature: float | None = None
    color: str | None = None
    permission: Ruleset | None = None
    model: AgentModel | None = None
    variant: str | None = None
    prompt: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)
    steps: int | None = Field(default=None, gt=0)
    source_path: str | None = None


class AgentMarkdownMetadata(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str | None = None
    disable: bool = False
    description: str | None = None
    mode: AgentModeName | None = None
    hidden: bool | None = None
    top_p: float | None = Field(default=None, validation_alias=AliasChoices("top_p", "topP"))
    temperature: float | None = None
    color: str | None = None
    permission: object | None = None
    model: str | None = None
    variant: str | None = None
    prompt: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)
    steps: int | None = Field(default=None, validation_alias=AliasChoices("steps", "maxSteps"))
    tools: dict[str, bool] | None = None

    @field_validator("name", "description", "color", "model", "variant", "prompt", mode="before")
    @staticmethod
    def _validate_optional_string(value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("must be a string")
        stripped = value.strip()
        return stripped or None

    @field_validator("disable", "hidden", mode="before")
    @staticmethod
    def _validate_optional_boolean(value: Any) -> bool | None:
        if value is None:
            return None
        if not isinstance(value, bool):
            raise ValueError("must be a boolean")
        return value

    @field_validator("mode", mode="before")
    @staticmethod
    def _validate_mode(value: Any) -> AgentModeName | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("must be one of: subagent, primary, all")
        normalized = value.strip()
        if normalized not in {"subagent", "primary", "all"}:
            raise ValueError("must be one of: subagent, primary, all")
        return normalized

    @field_validator("top_p", "temperature", mode="before")
    @staticmethod
    def _validate_optional_number(value: Any) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError("must be a number")
        return float(value)

    @field_validator("steps", mode="before")
    @staticmethod
    def _validate_optional_positive_int(value: Any) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError("must be a positive integer")
        as_int = int(value)
        if as_int != value or as_int <= 0:
            raise ValueError("must be a positive integer")
        return as_int

    @field_validator("options", mode="before")
    @staticmethod
    def _validate_options(value: Any) -> dict[str, Any]:
        if value is None:
            return {}
        return AgentMarkdownParser.coerce_string_keyed_mapping(value, "options")

    @field_validator("tools", mode="before")
    @staticmethod
    def _validate_tools(value: Any) -> dict[str, bool] | None:
        if value is None:
            return None
        raw_mapping = AgentMarkdownParser.coerce_string_keyed_mapping(value, "tools")
        result: dict[str, bool] = {}
        for key, item in raw_mapping.items():
            if not isinstance(item, bool):
                raise ValueError("tool values must be booleans")
            result[key] = item
        return result


class AgentMarkdownParser:
    @staticmethod
    def read(path: Path) -> MarkdownFrontmatterDocument:
        return MarkdownFrontmatterParser.read(path)

    @staticmethod
    def load(path: Path, *, agent_root: Path) -> MarkdownAgentSpec:
        document = AgentMarkdownParser.read(path)
        metadata = AgentMarkdownMetadata.model_validate(document.metadata)
        return MarkdownAgentSpec(
            name=path.relative_to(agent_root).with_suffix("").as_posix(),
            disable=metadata.disable,
            description=metadata.description,
            mode=metadata.mode,
            hidden=metadata.hidden,
            topP=metadata.top_p,
            temperature=metadata.temperature,
            color=metadata.color,
            permission=AgentMarkdownParser.coerce_permission(
                permission=metadata.permission,
                tools=metadata.tools,
            ),
            model=AgentMarkdownParser.parse_model_ref(metadata.model),
            variant=metadata.variant,
            prompt=document.body or None,
            options=AgentMarkdownParser.collect_options(metadata),
            steps=metadata.steps,
            source_path=str(path),
        )

    @staticmethod
    def collect_options(metadata: AgentMarkdownMetadata) -> dict[str, Any]:
        options = dict(metadata.options)
        for key, value in (metadata.model_extra or {}).items():
            options[str(key)] = value
        return options

    @staticmethod
    def parse_model_ref(raw: str | None) -> AgentModel | None:
        value = (raw or "").strip()
        if not value or "/" not in value:
            return None
        provider_id, model_id = value.split("/", 1)
        provider_id = provider_id.strip()
        model_id = model_id.strip()
        if not provider_id or not model_id:
            return None
        return AgentModel(provider_id=provider_id, model_id=model_id)

    @staticmethod
    def coerce_string_keyed_mapping(value: object, field_name: str) -> dict[str, Any]:
        if not isinstance(value, Mapping):
            raise ValueError(f"`{field_name}` must be a mapping")
        result: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"`{field_name}` keys must be strings")
            result[key] = item
        return result

    @staticmethod
    def legacy_tools_to_ruleset(tools: Mapping[str, bool] | None) -> Ruleset | None:
        if tools is None:
            return None

        permission_config: dict[str, str] = {}
        for key, value in tools.items():
            canonical = str(key).strip().lower()
            if canonical in {"patch", "multiedit"}:
                canonical = "edit"
            if canonical == "list":
                canonical = "glob"
            permission_name = _C.ToolPermissionMap.canonical_permission_name(canonical)
            permission_config[permission_name] = "allow" if value else "deny"
        return PermissionNext.from_config(permission_config)

    @staticmethod
    def coerce_permission(
            *,
            permission: object | None,
            tools: Mapping[str, bool] | None,
    ) -> Ruleset | None:
        direct_rules: Ruleset | None = None
        if permission is not None:
            if isinstance(permission, Mapping):
                direct_rules = PermissionNext.from_config(
                    AgentMarkdownParser.coerce_string_keyed_mapping(permission, "permission")
                )
            elif isinstance(permission, list):
                try:
                    direct_rules = _RULESET_ADAPTER.validate_python(permission)
                except ValidationError as exc:
                    raise ValueError("`permission` must be a valid ruleset") from exc
            else:
                raise ValueError("`permission` must be a mapping or list")

        legacy_rules = AgentMarkdownParser.legacy_tools_to_ruleset(tools)
        if direct_rules and legacy_rules:
            return PermissionNext.merge(legacy_rules, direct_rules)
        return direct_rules or legacy_rules


class AgentRegistry:
    _SKIP_MARKDOWN_FILES: ClassVar[frozenset[str]] = frozenset({"README.md", "readme.md"})
    _BUILTIN: ClassVar[dict[str, AgentInfo]] = {
        "build": AgentInfo(
            name="build",
            description="The default agent. Executes tools based on configured permissions.",
            mode="primary",
            native=True,
            options={},
        ),
        "plan": AgentInfo(
            name="plan",
            description="Plan mode. Disallows all edit tools.",
            mode="primary",
            native=True,
            options={},
        ),
        "general": AgentInfo(
            name="general",
            description=(
                "General-purpose agent for researching complex questions and executing multi-step tasks. "
                "Use this agent to execute multiple units of work in parallel."
            ),
            mode="subagent",
            native=True,
            options={},
        ),
        "explore": AgentInfo(
            name="explore",
            description=(
                'Fast agent specialized for exploring codebases. Use this when you need to quickly find files '
                'by patterns (eg. "src/components/**/*.tsx"), search code for keywords (eg. "API endpoints"), '
                'or answer questions about the codebase (eg. "how do API endpoints work?"). '
                'When calling this agent, specify the desired thoroughness level: "quick" for basic searches, '
                '"medium" for moderate exploration, or "very thorough" for comprehensive analysis across '
                "multiple locations and naming conventions."
            ),
            prompt=_PROMPT_EXPLORE,
            mode="subagent",
            native=True,
            options={},
        ),
        "compaction": AgentInfo(
            name="compaction",
            mode="primary",
            native=True,
            hidden=True,
            prompt=_PROMPT_COMPACTION,
            options={},
        ),
        "title": AgentInfo(
            name="title",
            mode="primary",
            native=True,
            hidden=True,
            temperature=0.5,
            prompt=_PROMPT_TITLE,
            options={},
        ),
        "summary": AgentInfo(
            name="summary",
            mode="primary",
            native=True,
            hidden=True,
            prompt=_PROMPT_SUMMARY,
            options={},
        ),
        "url_analyzer": AgentInfo(
            name="url_analyzer",
            mode="primary",
            native=True,
            hidden=True,
            temperature=0.3,
            prompt=_PROMPT_URL_ANALYZER,
            options={},
        ),
    }

    @staticmethod
    def builtin_agents() -> dict[str, AgentInfo]:
        return {
            name: agent.model_copy(deep=True)
            for name, agent in AgentRegistry._BUILTIN.items()
        }

    @staticmethod
    def agent_roots(cwd: str | Path | None) -> tuple[Path, ...]:
        return _C.PathConstants.layered_extension_paths("agents", cwd=cwd)

    @staticmethod
    def scan_markdown_agents(cwd: str | Path | None) -> list[MarkdownAgentSpec]:
        result: list[MarkdownAgentSpec] = []
        for agent_root in AgentRegistry.agent_roots(cwd):
            if not agent_root.is_dir():
                continue
            for item in sorted(agent_root.rglob("*.md")):
                if item.name in AgentRegistry._SKIP_MARKDOWN_FILES:
                    continue
                try:
                    result.append(AgentMarkdownParser.load(item, agent_root=agent_root))
                except Exception as exc:
                    logger.warning("Failed to load markdown agent from {}: {}", item, exc)
        return result

    @staticmethod
    def merge_options(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
        merged = dict(base)
        for key, value in override.items():
            if isinstance(merged.get(key), dict) and isinstance(value, dict):
                merged[key] = AgentRegistry.merge_options(merged[key], value)
            else:
                merged[key] = value
        return merged

    @staticmethod
    def merge_agent(base: AgentInfo | None, spec: MarkdownAgentSpec) -> AgentInfo:
        item = base.model_copy(deep=True) if base is not None else AgentInfo(
            name=spec.name,
            mode="all",
            native=False,
            options={},
        )
        item.name = spec.name
        item.description = spec.description if spec.description is not None else item.description
        item.mode = spec.mode or item.mode
        item.hidden = spec.hidden if spec.hidden is not None else item.hidden
        item.top_p = spec.topP if spec.topP is not None else item.top_p
        item.temperature = spec.temperature if spec.temperature is not None else item.temperature
        item.color = spec.color if spec.color is not None else item.color
        item.model = spec.model or item.model
        item.variant = spec.variant if spec.variant is not None else item.variant
        item.prompt = spec.prompt if spec.prompt is not None else item.prompt
        item.steps = spec.steps if spec.steps is not None else item.steps
        item.options = AgentRegistry.merge_options(item.options, spec.options)
        if spec.permission:
            item.permission = PermissionNext.merge(item.permission or [], spec.permission)
        return item

    @staticmethod
    def build(cwd: str | Path | None) -> dict[str, AgentInfo]:
        agents = AgentRegistry.builtin_agents()
        for spec in AgentRegistry.scan_markdown_agents(cwd):
            if spec.disable:
                agents.pop(spec.name, None)
                continue
            agents[spec.name] = AgentRegistry.merge_agent(agents.get(spec.name), spec)
        return agents

    @staticmethod
    def init_state() -> dict[str, AgentInfo]:
        return AgentRegistry.build(Instance.worktree())


class Agent:
    _state = Instance.state(AgentRegistry.init_state)

    @staticmethod
    async def get(name: str) -> AgentInfo | None:
        return Agent._state().get(name)

    @staticmethod
    async def list() -> List[AgentInfo]:
        """
        按 default_agent 优先排序（desc），无配置时默认 build 排第一。
        """
        cfg_default = SettingsStore.current().code.agent.default_agent
        result = list(Agent._state().values())
        result.sort(
            key=lambda agent: not (agent.name == cfg_default if cfg_default else agent.name == "build"),
        )
        return result

    @staticmethod
    async def default_agent() -> str:
        cfg_default = SettingsStore.current().code.agent.default_agent
        agents = Agent._state()

        if cfg_default is not None:
            agent = agents.get(cfg_default)
            if not agent:
                raise RuntimeError(f'default agent "{cfg_default}" not found')
            if agent.mode == "subagent":
                raise RuntimeError(f'default agent "{cfg_default}" is a subagent')
            if agent.hidden:
                raise RuntimeError(f'default agent "{cfg_default}" is hidden')
            return agent.name

        primary_visible = next(
            (agent for agent in agents.values() if agent.mode != "subagent" and agent.hidden is not True),
            None,
        )
        if not primary_visible:
            raise RuntimeError("no primary visible agent found")
        return primary_visible.name

    @staticmethod
    async def list_session_mode_agents() -> List[AgentInfo]:
        return [
            agent
            for agent in await Agent.list()
            if agent.mode != "subagent" and agent.hidden is not True and agent.native is True
        ]

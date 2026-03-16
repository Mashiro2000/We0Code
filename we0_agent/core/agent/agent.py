"""
Agent namespace
"""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from we0_agent.common.domain.entities.permission import Ruleset
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.project.instance import Instance

# ---------------------------------------------------------------------------
# Prompt 常量 — 从 PromptRegistry 获取
# ---------------------------------------------------------------------------

from we0_agent.common.constants.constants import Constants as _C
from we0_agent.core.session.prompt_registry import prompts as _prompts

_PROMPT_TITLE = _prompts.get(_C.PromptKeys.AGENT_TITLE)
_PROMPT_SUMMARY = _prompts.get(_C.PromptKeys.AGENT_SUMMARY)
_PROMPT_EXPLORE = _prompts.get(_C.PromptKeys.AGENT_EXPLORE)
_PROMPT_URL_ANALYZER = _prompts.get(_C.PromptKeys.AGENT_URL_ANALYZER)
_PROMPT_COMPACTION = _prompts.get(_C.PromptKeys.AGENT_COMPACTION)


# ---------------------------------------------------------------------------
# AgentModel
# ---------------------------------------------------------------------------

class AgentModel(BaseModel):
    model_id: str
    provider_id: str


# ---------------------------------------------------------------------------
# AgentInfo
# ---------------------------------------------------------------------------

class AgentInfo(BaseModel):
    name: str
    description: Optional[str] = None
    mode: Literal["subagent", "primary", "all"]
    native: Optional[bool] = None
    hidden: Optional[bool] = None
    top_p: Optional[float] = Field(default=None, alias="topP")
    temperature: Optional[float] = None
    color: Optional[str] = None
    permission: Optional[Ruleset] = None
    model: Optional[AgentModel] = None
    variant: Optional[str] = None
    prompt: Optional[str] = None
    tools: List[str] = Field(default_factory=list)
    skills: List[str] = Field(default_factory=list)
    options: Dict[str, Any] = Field(default_factory=dict)
    # steps: z.number().int().positive().optional()
    steps: Optional[int] = Field(default=None, gt=0)

    model_config = {"populate_by_name": True}


# ---------------------------------------------------------------------------
# 内置 agents
# ---------------------------------------------------------------------------

_BUILTIN: Dict[str, AgentInfo] = {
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


# ---------------------------------------------------------------------------
# state 初始化
# ---------------------------------------------------------------------------

def _init_state() -> Dict[str, AgentInfo]:
    """
    初始化逻辑：
    - 从内置 agents 开始
    - 后续可合并 settings.json 中的用户覆盖
    """
    # TODO: 读取 settings.json 并合并用户自定义 agent 配置
    return _BUILTIN





# ---------------------------------------------------------------------------
# Agent namespace
# ---------------------------------------------------------------------------

class Agent:
    _state = Instance.state(_init_state)
    @staticmethod
    async def get(name: str) -> Optional[AgentInfo]:
        return Agent._state().get(name)

    @staticmethod
    async def list() -> List[AgentInfo]:
        """
        按 default_agent 优先排序（desc），无配置时默认 build 排第一。
        """
        cfg_default = SettingsStore.current().agent.default_agent
        result = list(Agent._state().values())
        result.sort(
            key=lambda a: not (a.name == cfg_default if cfg_default else a.name == "build"),
        )
        return result

    @staticmethod
    async def default_agent() -> str:
        cfg_default = SettingsStore.current().agent.default_agent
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
            (a for a in agents.values() if a.mode != "subagent" and a.hidden is not True),
            None,
        )
        if not primary_visible:
            raise RuntimeError("no primary visible agent found")
        return primary_visible.name

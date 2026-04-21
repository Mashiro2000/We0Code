from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

TaskKind = Literal["shell", "agent"]
ToolProgressStatus = Literal["running", "completed", "error"]


@dataclass(frozen=True, slots=True)
class TaskItem:
    key: str
    kind: TaskKind
    id: str
    title: str
    status: str
    duration: float
    output_file: str
    session_id: str = ""
    team_name: str = ""
    command: str = ""
    description: str = ""
    agent_type: str = ""
    token_count: int = 0
    tool_use_count: int = 0
    result: str | None = None
    error: str | None = None
    recent_activity: str = ""
    owner_name: str = ""
    passive_wait_message: str = ""

    @property
    def is_running(self) -> bool:
        return self.status == "running"


@dataclass(frozen=True, slots=True)
class TaskSnapshot:
    shells: tuple[TaskItem, ...]
    agents: tuple[TaskItem, ...]

    @property
    def items(self) -> tuple[TaskItem, ...]:
        return self.shells + self.agents

    @property
    def active_shells(self) -> int:
        return sum(1 for item in self.shells if item.is_running)

    @property
    def active_agents(self) -> int:
        return sum(1 for item in self.agents if item.is_running)


@dataclass(frozen=True, slots=True)
class AgentDetail:
    prompt_lines: tuple[str, ...] = ()
    recent_tools: tuple["AgentToolProgress", ...] = ()
    tool_use_count: int = 0
    token_count: int = 0


@dataclass(frozen=True, slots=True)
class AgentToolProgress:
    title: str
    status: ToolProgressStatus

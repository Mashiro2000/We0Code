from __future__ import annotations

from collections.abc import Callable
from typing import Any

from we0_agent.tui.tasks.models import TaskItem


class TaskActions:
    def __init__(
            self,
            *,
            shell_manager_getter: Callable[[], Any],
            agent_manager_getter: Callable[[], Any],
    ) -> None:
        self._shell_manager_getter = shell_manager_getter
        self._agent_manager_getter = agent_manager_getter

    async def stop_item(self, item: TaskItem | None) -> str:
        if item is None:
            return "No background tasks"

        if item.kind == "shell":
            result = await self._shell_manager_getter().kill_shell(item.id)
            return result.message

        agent_manager = self._agent_manager_getter()
        agent = agent_manager.get(item.id)
        if agent is None:
            if item.agent_type == "dream":
                return f"Dream {item.id} not found"
            return f"Agent {item.id} not found"

        cancelled = await agent_manager.cancel(item.id)
        if cancelled:
            if item.agent_type == "dream":
                return f"Dream {item.id} cancelled"
            return f"Agent {item.id} cancelled"
        if item.agent_type == "dream":
            return f"Dream {item.id} is already {agent.status}"
        return f"Agent {item.id} is already {agent.status}"

    async def stop_all_agents(self, agents: tuple[TaskItem, ...]) -> str:
        running = [item for item in agents if item.is_running]
        if not running:
            return "No running agents"

        agent_manager = self._agent_manager_getter()
        stopped = 0
        for item in running:
            if await agent_manager.cancel(item.id):
                stopped += 1
        return f"Cancelled {stopped} running agent(s)"

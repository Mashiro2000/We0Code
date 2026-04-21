from __future__ import annotations

from we0_agent.core.background.agent_manager import get_agent_manager
from we0_agent.core.background.shell_manager import get_shell_manager
from we0_agent.tui.tasks.store import TaskStore
from we0_agent.tui.tasks.models import TaskSnapshot


def build_task_snapshot() -> TaskSnapshot:
    return TaskStore(
        shells_provider=lambda: get_shell_manager().list_shells(),
        agents_provider=lambda: get_agent_manager().list_agents(),
    ).build_snapshot()

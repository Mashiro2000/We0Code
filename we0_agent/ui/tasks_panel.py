from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from prompt_toolkit.formatted_text import FormattedText

from we0_agent.core.background.agent_manager import get_agent_manager
from we0_agent.core.background.shell_manager import get_shell_manager
from we0_agent.ui.layout import InputFrameRenderer
from we0_agent.ui.tasks.actions import TaskActions
from we0_agent.ui.tasks.models import TaskItem, TaskSnapshot
from we0_agent.ui.tasks.render import (
    render_agent_detail,
    render_shell_detail,
    render_task_list,
)
from we0_agent.ui.tasks.store import TaskStore

TaskPanelItem = TaskItem
TaskPanelSnapshot = TaskSnapshot


@dataclass(slots=True)
class TaskPanelController:
    _open: bool = False

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False

    @property
    def is_open(self) -> bool:
        return self._open


def build_task_snapshot() -> TaskPanelSnapshot:
    return TaskStore(
        shells_provider=lambda: get_shell_manager().list_shells(),
        agents_provider=lambda: get_agent_manager().list_agents(),
    ).build_snapshot()


class TaskPanel:
    def __init__(
            self,
            controller: TaskPanelController,
            *,
            notify: Callable[[str], None],
            input_frame: InputFrameRenderer | None = None,
    ) -> None:
        self._controller = controller
        self._notify = notify
        self._input_frame = input_frame or InputFrameRenderer()
        self._selected_key: str | None = None
        self._detail_key: str | None = None
        self._store = TaskStore(
            shells_provider=lambda: get_shell_manager().list_shells(),
            agents_provider=lambda: get_agent_manager().list_agents(),
        )
        self._actions = TaskActions(
            shell_manager_getter=get_shell_manager,
            agent_manager_getter=get_agent_manager,
        )

    @property
    def is_open(self) -> bool:
        return self._controller.is_open

    @property
    def in_detail(self) -> bool:
        return self._detail_key is not None

    def open(self) -> None:
        self._controller.open()
        self._refresh_selection()

    def close(self) -> None:
        self._controller.close()
        self._detail_key = None

    def close_to_input(self) -> None:
        self.close()

    def move(self, delta: int) -> None:
        snapshot = self._refresh_selection()
        items = snapshot.items
        if not items or self._detail_key is not None:
            return
        current_index = self._selected_index(items)
        self._selected_key = items[max(0, min(len(items) - 1, current_index + delta))].key

    def open_detail(self) -> None:
        item = self.current_item()
        if item is None:
            self._notify("No background tasks")
            return
        self._detail_key = item.key

    def go_back(self) -> None:
        self._detail_key = None

    def current_item(self) -> TaskPanelItem | None:
        snapshot = self._refresh_selection()
        items = snapshot.items
        if not items:
            return None
        current_key = self._detail_key or self._selected_key
        for item in items:
            if item.key == current_key:
                return item
        return items[0]

    def has_active_tasks(self) -> bool:
        snapshot = self._store.build_snapshot()
        return snapshot.active_shells > 0 or snapshot.active_agents > 0

    async def stop_selected(self) -> None:
        message = await self._actions.stop_item(self.current_item())
        self._notify(message)
        self._refresh_selection()

    async def stop_all_agents(self) -> None:
        snapshot = self._refresh_selection()
        self._notify(await self._actions.stop_all_agents(snapshot.agents))
        self._refresh_selection()

    def render(self, *, width: int, toast_text: str = "") -> FormattedText:
        snapshot = self._refresh_selection()
        if self._detail_key is not None:
            item = self.current_item()
            if item is None:
                self._detail_key = None
                return render_task_list(
                    snapshot,
                    selected_key=self._selected_key,
                    width=width,
                    input_frame=self._input_frame,
                    toast_text=toast_text,
                )
            return self._render_detail(item, width=width, toast_text=toast_text)
        return render_task_list(
            snapshot,
            selected_key=self._selected_key,
            width=width,
            input_frame=self._input_frame,
            toast_text=toast_text,
        )

    def _refresh_selection(self) -> TaskPanelSnapshot:
        snapshot = self._store.build_snapshot()
        items = snapshot.items
        if not items:
            self._selected_key = None
            self._detail_key = None
            return snapshot

        keys = {item.key for item in items}
        if self._selected_key not in keys:
            self._selected_key = items[0].key
        if self._detail_key not in keys:
            self._detail_key = None
        return snapshot

    def _selected_index(self, items: tuple[TaskPanelItem, ...]) -> int:
        current = self._selected_key
        if current is None:
            return 0
        for idx, item in enumerate(items):
            if item.key == current:
                return idx
        return 0

    def _render_detail(
            self,
            item: TaskPanelItem,
            *,
            width: int,
            toast_text: str,
    ) -> FormattedText:
        if item.kind == "shell":
            output_lines, total_lines = self._store.read_shell_output(item.output_file)
            return render_shell_detail(
                item,
                output_lines=output_lines,
                total_lines=total_lines,
                width=width,
                input_frame=self._input_frame,
                toast_text=toast_text,
            )

        return render_agent_detail(
            item,
            detail=self._store.read_agent_detail(item),
            width=width,
            input_frame=self._input_frame,
            toast_text=toast_text,
        )

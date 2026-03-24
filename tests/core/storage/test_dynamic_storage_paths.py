from __future__ import annotations

from pathlib import Path
from typing import Protocol

import pytest

from we0_agent.common.constants.constants import Constants
from we0_agent.core.project.instance import Instance
from we0_agent.core.storage.cron_storage import CronStorageState
from we0_agent.core.storage.task_storage import TaskStorageState
from we0_agent.core.storage.todo_storage import TodoStorageState
from we0_agent.core.storage.tool_output_storage import ToolOutputStorageState


class _StorageStateProtocol(Protocol):
    _base_dir: Path | None
    _default_base_dir: Path | None

    @classmethod
    async def get_base_dir(cls) -> Path:
        ...


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state_cls", "suffix"),
    [
        (TaskStorageState, Path("sessions")),
        (TodoStorageState, Path("sessions")),
        (CronStorageState, Path("sessions")),
        (ToolOutputStorageState, Path("sessions")),
    ],
)
async def test_storage_base_dirs_follow_dynamic_we0claw_root(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    state_cls: type[_StorageStateProtocol],
    suffix: Path,
) -> None:
    old_base_dir = getattr(state_cls, "_base_dir")
    old_default_base_dir = getattr(state_cls, "_default_base_dir")
    try:
        first_root = tmp_path / "first"
        second_root = tmp_path / "second"
        workspace = tmp_path / "workspace"
        workspace.mkdir()

        monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(first_root))
        setattr(state_cls, "_base_dir", None)
        setattr(state_cls, "_default_base_dir", None)

        async def _get_base_dir() -> tuple[str, Path]:
            return Instance.project().id, await state_cls.get_base_dir()

        project_id, first = await Instance.provide(workspace.as_posix(), _get_base_dir)

        monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(second_root))
        _, second = await Instance.provide(workspace.as_posix(), _get_base_dir)

        assert first == first_root / "projects" / project_id / suffix
        assert second == second_root / "projects" / project_id / suffix
    finally:
        setattr(state_cls, "_base_dir", old_base_dir)
        setattr(state_cls, "_default_base_dir", old_default_base_dir)
        await Instance.dispose_all()

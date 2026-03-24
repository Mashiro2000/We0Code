import asyncio
import os
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.permission import PermissionRule
from we0_agent.core.session.helper import loop_helper
from we0_agent.core.session.helper.loop_helper import truncate_output
from we0_agent.core.storage.tool_output_storage import ToolOutputStorageState


@pytest.fixture(autouse=True)
def _reset_tool_output_storage() -> Iterator[None]:
    old_base_dir = ToolOutputStorageState._base_dir
    old_default_base_dir = ToolOutputStorageState._default_base_dir
    old_cleanup_lock = ToolOutputStorageState._cleanup_lock
    old_last_cleanup_at = ToolOutputStorageState._last_cleanup_at
    old_max_lines = loop_helper.MAX_TRUNCATE_LINES
    old_max_bytes = loop_helper.MAX_TRUNCATE_BYTES
    try:
        ToolOutputStorageState._base_dir = None
        ToolOutputStorageState._default_base_dir = None
        ToolOutputStorageState._cleanup_lock = None
        ToolOutputStorageState._last_cleanup_at = 0.0
        yield
    finally:
        ToolOutputStorageState._base_dir = old_base_dir
        ToolOutputStorageState._default_base_dir = old_default_base_dir
        ToolOutputStorageState._cleanup_lock = old_cleanup_lock
        ToolOutputStorageState._last_cleanup_at = old_last_cleanup_at
        loop_helper.MAX_TRUNCATE_LINES = old_max_lines
        loop_helper.MAX_TRUNCATE_BYTES = old_max_bytes


@pytest.mark.asyncio
async def test_tool_output_storage_groups_outputs_by_session_and_tool_id(tmp_path: Path) -> None:
    ToolOutputStorageState._base_dir = tmp_path

    first = await ToolOutputStorageState.write_output("session-1", "call-1", "first output")
    second = await ToolOutputStorageState.write_output("session-1", "call-2", "second output")

    assert first == tmp_path / "session-1" / "tool_outputs" / "call-1.txt"
    assert second == tmp_path / "session-1" / "tool_outputs" / "call-2.txt"
    assert await asyncio.to_thread(first.read_text, "utf-8") == "first output"
    assert await asyncio.to_thread(second.read_text, "utf-8") == "second output"


@pytest.mark.asyncio
async def test_tool_output_storage_overwrites_same_tool_id(tmp_path: Path) -> None:
    ToolOutputStorageState._base_dir = tmp_path

    first = await ToolOutputStorageState.write_output("session-1", "call-1", "first output")
    second = await ToolOutputStorageState.write_output("session-1", "call-1", "second output")

    assert first == second
    assert await asyncio.to_thread(second.read_text, "utf-8") == "second output"


@pytest.mark.asyncio
async def test_truncate_output_writes_full_content_and_returns_path_hint(tmp_path: Path) -> None:
    ToolOutputStorageState._base_dir = tmp_path
    loop_helper.MAX_TRUNCATE_LINES = 1
    loop_helper.MAX_TRUNCATE_BYTES = 1024

    result = await truncate_output("line-1\nline-2", session_id="session-1", tool_id="call-1")

    assert result.truncated is True
    assert result.output_path == (tmp_path / "session-1" / "tool_outputs" / "call-1.txt").as_posix()
    assert "line-1" in result.content
    assert "line-2" not in result.content
    assert "...1 lines truncated..." in result.content
    assert "Full output saved to:" in result.content
    assert result.output_path is not None
    assert result.output_path in result.content
    assert await asyncio.to_thread(Path(result.output_path).read_text, "utf-8") == "line-1\nline-2"


@pytest.mark.asyncio
async def test_truncate_output_uses_task_hint_when_agent_can_delegate(tmp_path: Path) -> None:
    ToolOutputStorageState._base_dir = tmp_path
    loop_helper.MAX_TRUNCATE_LINES = 1
    loop_helper.MAX_TRUNCATE_BYTES = 1024

    result = await truncate_output(
        "line-1\nline-2",
        session_id="session-1",
        tool_id="call-1",
        agent=SimpleNamespace(
            permission=[
                PermissionRule(
                    permission=Constants.PermissionNames.TASK,
                    action="allow",
                    pattern="*",
                )
            ]
        ),
    )

    assert result.truncated is True
    assert "Use the Task tool" in result.content


@pytest.mark.asyncio
async def test_cleanup_expired_removes_old_files_and_empty_session_dirs(tmp_path: Path) -> None:
    ToolOutputStorageState._base_dir = tmp_path
    current = time.time()
    cutoff = current - ToolOutputStorageState.RETENTION_SECONDS

    stale = tmp_path / "session-1" / "tool_outputs" / "call-1.txt"
    fresh = tmp_path / "session-2" / "tool_outputs" / "call-2.txt"
    stale.parent.mkdir(parents=True, exist_ok=True)
    fresh.parent.mkdir(parents=True, exist_ok=True)
    stale.write_text("old", encoding="utf-8")
    fresh.write_text("new", encoding="utf-8")
    os.utime(stale, (cutoff - 10, cutoff - 10))
    os.utime(fresh, (current, current))

    removed = await ToolOutputStorageState.cleanup_expired(now=current)

    assert removed == 1
    assert not stale.exists()
    assert not stale.parent.exists()
    assert fresh.exists()


@pytest.mark.asyncio
async def test_write_output_runs_cleanup_when_due(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ToolOutputStorageState._base_dir = tmp_path
    ToolOutputStorageState._last_cleanup_at = 0.0
    captured: list[float] = []

    async def _fake_cleanup_if_due(now=None):
        captured.append(now if now is not None else -1.0)
        return 0

    monkeypatch.setattr(ToolOutputStorageState, "cleanup_if_due", _fake_cleanup_if_due)

    await ToolOutputStorageState.write_output("session-1", "call-1", "content")

    assert captured == [-1.0]

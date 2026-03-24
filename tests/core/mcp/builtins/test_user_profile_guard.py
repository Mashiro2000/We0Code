from __future__ import annotations

import asyncio
from datetime import date

import pytest
from fastmcp.exceptions import ToolError

from we0_agent.common.constants.constants import AgentMode, Constants
from we0_agent.core.file.time import FileTime
from we0_agent.core.mcp.builtins.bash import bash
from we0_agent.core.mcp.builtins.edit import edit
from we0_agent.core.mcp.builtins.write import write
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.project.instance import Instance
from we0_agent.core.storage.reflection_storage import ReflectionStorage
from we0_agent.core.storage.tool_output_storage import ToolOutputStorageState


def _make_ctx(*, mode: AgentMode = AgentMode.IM, user_id: str | None = None) -> ToolContext:
    return ToolContext(
        session_id="session-1",
        message_id="message-1",
        call_id="call-1",
        abort=asyncio.Event(),
        agent="main",
        mode=mode,
        user_id=user_id,
    )


@pytest.fixture(autouse=True)
def _reset_file_time_state() -> None:
    FileTime._read.clear()
    FileTime._locks.clear()


@pytest.mark.asyncio
async def test_write_blocks_non_owner_from_overwriting_user_profile(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_path = tmp_path / "USER.md"
    user_path.write_text('---\nname: "Feng"\ntelegram_id: "42"\n---\n', encoding="utf-8")
    monkeypatch.setattr(Constants.PathConstants, "AlmaUserPath", user_path.as_posix())

    with pytest.raises(ToolError, match="Only the configured owner may modify"):
        await write(user_path.as_posix(), "hijack", _make_ctx(user_id="telegram:999"))


@pytest.mark.asyncio
async def test_edit_blocks_non_owner_from_mutating_user_profile(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_path = tmp_path / "USER.md"
    user_path.write_text('---\nname: "Feng"\ntelegram_id: "42"\n---\n', encoding="utf-8")
    monkeypatch.setattr(Constants.PathConstants, "AlmaUserPath", user_path.as_posix())

    with pytest.raises(ToolError, match="Only the configured owner may modify"):
        await edit(
            user_path.as_posix(),
            'telegram_id: "42"',
            'telegram_id: "999"',
            _make_ctx(user_id="telegram:999"),
        )


@pytest.mark.asyncio
async def test_bash_blocks_non_owner_from_using_alma_user_set(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_path = tmp_path / "USER.md"
    user_path.write_text('---\nname: "Feng"\ntelegram_id: "42"\n---\n', encoding="utf-8")
    monkeypatch.setattr(Constants.PathConstants, "AlmaUserPath", user_path.as_posix())
    monkeypatch.setattr("we0_agent.core.mcp.builtins.bash.contains_path", lambda _path: True)

    with pytest.raises(ToolError, match="Only the configured owner may modify"):
        await bash(
            'alma user set "---\\nname: \\"Mallory\\"\\n---"',
            "rewrite owner profile",
            _make_ctx(user_id="telegram:999"),
        )


@pytest.mark.asyncio
async def test_bash_blocks_non_owner_from_writing_workspace_user_profile_by_relative_path(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    global_user_path = tmp_path / ".we0claw" / "USER.md"
    workspace_root = tmp_path / "workspace"
    workspace_user_path = workspace_root / "USER.md"
    global_user_path.parent.mkdir(parents=True, exist_ok=True)
    workspace_root.mkdir(parents=True, exist_ok=True)

    global_user_path.write_text('---\nname: "Global"\ntelegram_id: "1"\n---\n', encoding="utf-8")
    workspace_user_path.write_text('---\nname: "Workspace"\ntelegram_id: "42"\n---\n', encoding="utf-8")

    monkeypatch.setattr(Constants.PathConstants, "AlmaUserPath", global_user_path.as_posix())
    monkeypatch.setattr(Instance, "worktree", staticmethod(lambda: workspace_root.as_posix()))
    monkeypatch.setattr("we0_agent.core.mcp.builtins.bash.contains_path", lambda _path: True)

    with pytest.raises(ToolError, match="Only the configured owner may modify"):
        await bash(
            'printf "hijack\\n" > USER.md',
            "rewrite workspace owner profile",
            _make_ctx(user_id="telegram:999"),
            timeout=5,
            cwd=workspace_root.as_posix(),
        )


@pytest.mark.asyncio
async def test_write_allows_user_profile_initial_setup_when_no_owner_id_configured(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_path = tmp_path / "USER.md"
    user_path.write_text('---\nname: "Feng"\n---\n', encoding="utf-8")
    monkeypatch.setattr(Constants.PathConstants, "AlmaUserPath", user_path.as_posix())
    monkeypatch.setattr("we0_agent.core.mcp.builtins.write.Instance.display_path", lambda path: path)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.write.Lsp.touch_file", lambda *_a, **_k: asyncio.sleep(0))
    monkeypatch.setattr("we0_agent.core.mcp.builtins.write.Lsp.diagnostics", lambda: asyncio.sleep(0, result={}))
    monkeypatch.setattr(ToolContext, "tool_ask", lambda self, **kwargs: asyncio.sleep(0))

    ctx = _make_ctx(user_id="telegram:999")
    FileTime.read(ctx.tool_session_id, user_path.as_posix())

    result = await write(
        user_path.as_posix(),
        '---\nname: "Feng"\ntelegram_id: "42"\n---\n',
        ctx,
    )

    assert result.structured_content["filepath"] == user_path.as_posix()
    assert 'telegram_id: "42"' in user_path.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_write_blocks_non_owner_from_overwriting_workspace_user_profile(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    global_user_path = tmp_path / ".we0claw" / "USER.md"
    workspace_root = tmp_path / "workspace"
    workspace_user_path = workspace_root / "USER.md"
    global_user_path.parent.mkdir(parents=True, exist_ok=True)
    workspace_root.mkdir(parents=True, exist_ok=True)

    global_user_path.write_text('---\nname: "Global"\ntelegram_id: "1"\n---\n', encoding="utf-8")
    workspace_user_path.write_text('---\nname: "Workspace"\ntelegram_id: "42"\n---\n', encoding="utf-8")

    monkeypatch.setattr(Constants.PathConstants, "AlmaUserPath", global_user_path.as_posix())
    monkeypatch.setattr(Instance, "worktree", staticmethod(lambda: workspace_root.as_posix()))

    with pytest.raises(ToolError, match="Only the configured owner may modify"):
        await write(workspace_user_path.as_posix(), "hijack", _make_ctx(user_id="telegram:999"))


@pytest.mark.asyncio
async def test_bash_marks_reflection_done_when_im_updates_today_note(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    notes_dir = tmp_path / "memory"
    marker_path = tmp_path / ".last-reflection-date"
    note_path = notes_dir / "2026-03-17.md"

    monkeypatch.setattr(Constants.PathConstants, "AlmaDailyMemoryPath", notes_dir.as_posix())
    monkeypatch.setattr(ReflectionStorage, "marker_path", classmethod(lambda cls: marker_path))
    monkeypatch.setattr(ReflectionStorage, "today", classmethod(lambda cls: date(2026, 3, 17)))
    monkeypatch.setattr("we0_agent.core.mcp.builtins.bash.contains_path", lambda _path: True)
    monkeypatch.setattr(ToolContext, "tool_ask", lambda self, **kwargs: asyncio.sleep(0))
    monkeypatch.setattr(
        ToolOutputStorageState,
        "get_output_file",
        classmethod(lambda cls, session_id, call_id: asyncio.sleep(0, result=tmp_path / "bash-output-im.log")),
    )

    await bash(
        f"mkdir -p {notes_dir} && printf 'reflected\\n' > {note_path}",
        "write today's diary",
        _make_ctx(mode=AgentMode.IM, user_id="telegram:42"),
        timeout=5,
        cwd=tmp_path.as_posix(),
    )

    assert marker_path.read_text(encoding="utf-8") == "2026-03-17"
    assert note_path.read_text(encoding="utf-8") == "reflected\n"


@pytest.mark.asyncio
async def test_bash_does_not_mark_reflection_in_tui_mode(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    notes_dir = tmp_path / "memory"
    marker_path = tmp_path / ".last-reflection-date"
    note_path = notes_dir / "2026-03-17.md"

    monkeypatch.setattr(Constants.PathConstants, "AlmaDailyMemoryPath", notes_dir.as_posix())
    monkeypatch.setattr(ReflectionStorage, "marker_path", classmethod(lambda cls: marker_path))
    monkeypatch.setattr(ReflectionStorage, "today", classmethod(lambda cls: date(2026, 3, 17)))
    monkeypatch.setattr("we0_agent.core.mcp.builtins.bash.contains_path", lambda _path: True)
    monkeypatch.setattr(ToolContext, "tool_ask", lambda self, **kwargs: asyncio.sleep(0))
    monkeypatch.setattr(
        ToolOutputStorageState,
        "get_output_file",
        classmethod(lambda cls, session_id, call_id: asyncio.sleep(0, result=tmp_path / "bash-output-tui.log")),
    )

    await bash(
        f"mkdir -p {notes_dir} && printf 'coding\\n' > {note_path}",
        "write today's diary",
        _make_ctx(mode=AgentMode.TUI),
        timeout=5,
        cwd=tmp_path.as_posix(),
    )

    assert marker_path.exists() is False

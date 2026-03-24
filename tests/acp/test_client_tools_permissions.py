from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
import acp

from we0_agent.acp.client_tools import build_client_tool_mount
from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.file.time import FileTime
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.project.instance import Instance


def _set_user_config_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(Constants.PathConstants, "We0clawDir", str(tmp_path / ".we0claw-user"))
    SettingsStore.clear_cache()


def _make_ctx(session_id: str = "session-1") -> ToolContext:
    return ToolContext(
        session_id=session_id,
        message_id="message-1",
        call_id="call-1",
        abort=asyncio.Event(),
        agent="main",
    )


class _StubACPClient:
    async def read_text_file(
        self,
        *,
        path: str,
        session_id: str,
        line: int | None = None,
        limit: int | None = None,
    ) -> Any:
        return SimpleNamespace(content="alpha\nbeta\n")

    async def write_text_file(
        self,
        *,
        content: str,
        path: str,
        session_id: str,
    ) -> Any:
        return None

    async def create_terminal(self, **_kwargs) -> Any:
        raise AssertionError("terminal should not be created before permission resolution")


@pytest.fixture(autouse=True)
def _reset_file_time_state() -> None:
    FileTime._read.clear()
    FileTime._locks.clear()


@pytest.mark.asyncio
async def test_acp_client_file_tools_skip_permission_prompts_for_project_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "repo"
    read_target = project_root / "src" / "note.txt"
    read_target.parent.mkdir(parents=True)
    read_target.write_text("alpha\nbeta\n", encoding="utf-8")
    (project_root / ".git").mkdir()

    async def _fail_tool_ask(*_args, **_kwargs) -> None:
        raise AssertionError("project ACP file tools should not trigger permission prompts")

    monkeypatch.setattr(ToolContext, "tool_ask", _fail_tool_ask)

    async def _run() -> None:
        mount = await build_client_tool_mount(
            client=cast(acp.Client, _StubACPClient()),
            capabilities={"fs": {"readTextFile": True, "writeTextFile": True}},
            session_id="session-1",
            cwd=project_root.as_posix(),
        )
        assert mount is not None

        read_tool = next(tool.fn for tool in mount.tools if tool.name == Constants.ToolNames.READ)
        write_tool = next(tool.fn for tool in mount.tools if tool.name == Constants.ToolNames.WRITE)
        edit_tool = next(tool.fn for tool in mount.tools if tool.name == Constants.ToolNames.EDIT)

        ctx = _make_ctx()
        await read_tool(filepath="src/note.txt", ctx=ctx, offset=None, limit=None)
        await write_tool(filepath="src/new.txt", content="hello", ctx=ctx)
        await edit_tool(
            filepath="src/created.txt",
            old_string="",
            new_string="hello",
            replace_all=False,
            ctx=ctx,
        )

    await Instance.provide(project_root.as_posix(), _run)


@pytest.mark.asyncio
async def test_acp_client_file_tools_use_exact_external_file_patterns(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "repo"
    external_file = tmp_path / "outside" / "note.txt"
    external_edit = tmp_path / "outside" / "edit.txt"
    project_root.mkdir()
    external_file.parent.mkdir(parents=True)
    external_file.write_text("alpha\nbeta\n", encoding="utf-8")
    external_edit.write_text("alpha\nbeta\n", encoding="utf-8")
    (project_root / ".git").mkdir()

    calls: list[dict[str, object]] = []

    async def _capture_tool_ask(
        self: ToolContext,
        permission,
        patterns=None,
        always=None,
        metadata=None,
        message=None,
    ) -> None:
        calls.append({
            "permission": permission,
            "patterns": list(patterns or []),
            "always": list(always or []),
        })
        return None

    monkeypatch.setattr(ToolContext, "tool_ask", _capture_tool_ask)

    async def _run() -> None:
        mount = await build_client_tool_mount(
            client=cast(acp.Client, _StubACPClient()),
            capabilities={"fs": {"readTextFile": True, "writeTextFile": True}},
            session_id="session-1",
            cwd=project_root.as_posix(),
        )
        assert mount is not None

        read_tool = next(tool.fn for tool in mount.tools if tool.name == Constants.ToolNames.READ)
        write_tool = next(tool.fn for tool in mount.tools if tool.name == Constants.ToolNames.WRITE)
        edit_tool = next(tool.fn for tool in mount.tools if tool.name == Constants.ToolNames.EDIT)

        ctx = _make_ctx()
        await read_tool(filepath=external_file.as_posix(), ctx=ctx, offset=None, limit=None)
        await write_tool(filepath=external_file.as_posix(), content="hello", ctx=ctx)
        FileTime.read(ctx.tool_session_id, external_edit.as_posix())
        await edit_tool(
            filepath=external_edit.as_posix(),
            old_string="alpha",
            new_string="hello",
            replace_all=False,
            ctx=ctx,
        )

    await Instance.provide(project_root.as_posix(), _run)

    assert calls == [
        {
            "permission": Constants.PermissionNames.READ,
            "patterns": [external_file.as_posix()],
            "always": [external_file.as_posix()],
        },
        {
            "permission": Constants.PermissionNames.WRITE,
            "patterns": [external_file.as_posix()],
            "always": [external_file.as_posix()],
        },
        {
            "permission": Constants.PermissionNames.EDIT,
            "patterns": [external_edit.as_posix()],
            "always": [external_edit.as_posix()],
        },
    ]


class _StopPermissionFlow(Exception):
    pass


class _FakeProc:
    def __init__(self, *, stdout: bytes = b"", stderr: bytes = b"", returncode: int = 0) -> None:
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode

    async def communicate(self) -> tuple[bytes, bytes]:
        return self._stdout, self._stderr


@pytest.mark.asyncio
async def test_acp_client_bash_uses_coarse_bash_permission_and_external_path_checks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "repo"
    external_file = tmp_path / "outside" / "note.txt"
    project_root.mkdir()
    external_file.parent.mkdir(parents=True)
    external_file.write_text("demo", encoding="utf-8")
    (project_root / ".git").mkdir()

    calls: list[dict[str, object]] = []

    async def _capture_tool_ask(
        self: ToolContext,
        permission,
        patterns=None,
        always=None,
        metadata=None,
        message=None,
    ) -> None:
        calls.append({
            "permission": permission,
            "patterns": list(patterns or []),
            "always": list(always or []),
        })
        if permission == Constants.PermissionNames.BASH:
            raise _StopPermissionFlow()
        return None

    async def _fake_create_subprocess_shell(*_args, **_kwargs) -> _FakeProc:
        return _FakeProc(stdout=f"{external_file.as_posix()}\n".encode("utf-8"))

    monkeypatch.setattr(ToolContext, "tool_ask", _capture_tool_ask)
    monkeypatch.setattr(asyncio, "create_subprocess_shell", _fake_create_subprocess_shell)

    async def _run() -> None:
        mount = await build_client_tool_mount(
            client=cast(acp.Client, _StubACPClient()),
            capabilities={"terminal": True},
            session_id="session-1",
            cwd=project_root.as_posix(),
        )
        assert mount is not None

        bash_tool = next(tool.fn for tool in mount.tools if tool.name == Constants.ToolNames.BASH)

        with pytest.raises(_StopPermissionFlow):
            await bash_tool(
                command=f'cat "{external_file.as_posix()}"',
                description="read external file",
                ctx=_make_ctx(),
                timeout=30,
                cwd=None,
                run_in_background=False,
            )

    await Instance.provide(project_root.as_posix(), _run)

    assert calls == [
        {
            "permission": Constants.PermissionNames.EXTERNAL_DIRECTORY,
            "patterns": [external_file.as_posix()],
            "always": [external_file.as_posix()],
        },
        {
            "permission": Constants.PermissionNames.BASH,
            "patterns": ["*"],
            "always": ["*"],
        },
    ]

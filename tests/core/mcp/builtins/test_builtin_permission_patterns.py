from __future__ import annotations

import asyncio
from pathlib import Path
from typing import cast

import pytest

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.mcp.builtins.agent import agent_tool
from we0_agent.core.mcp.builtins.bash import bash
from we0_agent.core.mcp.builtins.edit import edit
from we0_agent.core.mcp.builtins.glob import glob
from we0_agent.core.mcp.builtins.grep import grep
from we0_agent.core.mcp.builtins.lsp import Operations, lsp
from we0_agent.core.mcp.builtins.read import read
from we0_agent.core.mcp.builtins.write import write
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


class _FakeProc:
    def __init__(self, *, stdout: bytes = b"", stderr: bytes = b"", returncode: int = 1) -> None:
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode

    async def communicate(self) -> tuple[bytes, bytes]:
        return self._stdout, self._stderr


class _StopPermissionFlow(Exception):
    pass


@pytest.mark.asyncio
async def test_read_skips_permission_prompt_for_project_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "repo"
    file_path = project_root / "src" / "note.txt"
    file_path.parent.mkdir(parents=True)
    file_path.write_text("hello\n", encoding="utf-8")
    (project_root / ".git").mkdir()

    async def _noop_touch_file(*_args, **_kwargs) -> None:
        return None

    async def _fail_tool_ask(*_args, **_kwargs) -> None:
        raise AssertionError("project file reads should not trigger permission prompts")

    monkeypatch.setattr(ToolContext, "tool_ask", _fail_tool_ask)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.read.Lsp.touch_file", _noop_touch_file)

    async def _run() -> None:
        await read("src/note.txt", _make_ctx())

    await Instance.provide(project_root.as_posix(), _run)


@pytest.mark.asyncio
async def test_read_uses_canonical_file_permission_pattern_for_external_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "repo"
    external_file = tmp_path / "outside" / "note.txt"
    external_file.parent.mkdir(parents=True)
    external_file.write_text("hello\n", encoding="utf-8")
    project_root.mkdir()
    (project_root / ".git").mkdir()

    captured: dict[str, object] = {}

    async def _capture_tool_ask(
        self: ToolContext,
        permission,
        patterns=None,
        always=None,
        metadata=None,
        message=None,
    ) -> None:
        captured.update({
            "permission": permission,
            "patterns": list(patterns or []),
            "always": list(always or []),
        })
        return None

    async def _noop_touch_file(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(ToolContext, "tool_ask", _capture_tool_ask)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.read.Lsp.touch_file", _noop_touch_file)

    async def _run() -> None:
        await read(external_file.as_posix(), _make_ctx())

    await Instance.provide(project_root.as_posix(), _run)

    assert captured == {
        "permission": Constants.PermissionNames.READ,
        "patterns": [external_file.as_posix()],
        "always": [external_file.as_posix()],
    }


@pytest.mark.asyncio
async def test_write_and_edit_skip_permission_prompt_for_project_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "repo"
    src_dir = project_root / "src"
    src_dir.mkdir(parents=True)
    (project_root / ".git").mkdir()

    async def _fail_tool_ask(*_args, **_kwargs) -> None:
        raise AssertionError("project file mutations should not trigger permission prompts")

    async def _noop_touch_file(*_args, **_kwargs) -> None:
        return None

    async def _empty_diagnostics(*_args, **_kwargs):
        return {}

    monkeypatch.setattr(ToolContext, "tool_ask", _fail_tool_ask)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.write.Lsp.touch_file", _noop_touch_file)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.write.Lsp.diagnostics", _empty_diagnostics)

    async def _run() -> None:
        await write("src/new_file.txt", "hello", _make_ctx())
        project_edit_path = src_dir / "edit.txt"
        project_edit_path.write_text("", encoding="utf-8")
        await edit(
            filepath="src/edit.txt",
            old_string="",
            new_string="world",
            ctx=_make_ctx(),
        )

    await Instance.provide(project_root.as_posix(), _run)

    assert (src_dir / "new_file.txt").read_text(encoding="utf-8") == "hello"
    assert (src_dir / "edit.txt").read_text(encoding="utf-8") == "world"


@pytest.mark.asyncio
async def test_glob_and_grep_skip_permission_prompt_for_project_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "repo"
    src_dir = project_root / "src"
    src_dir.mkdir(parents=True)
    (project_root / ".git").mkdir()

    async def _fake_create_subprocess_exec(*_args, **_kwargs) -> _FakeProc:
        return _FakeProc()

    async def _fail_tool_ask(*_args, **_kwargs) -> None:
        raise AssertionError("project directory search should not trigger permission prompts")

    monkeypatch.setattr(ToolContext, "tool_ask", _fail_tool_ask)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_create_subprocess_exec)
    monkeypatch.setattr(Constants.PathConstants, "RipgrepPath", "rg")

    async def _run() -> None:
        await glob(pattern="*.py", path="src", ctx=_make_ctx())
        await grep(pattern="needle", path="src", ctx=_make_ctx())

    await Instance.provide(project_root.as_posix(), _run)

 

@pytest.mark.asyncio
async def test_glob_and_grep_use_directory_tree_permission_patterns_for_external_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "repo"
    external_dir = tmp_path / "outside" / "src"
    external_dir.mkdir(parents=True)
    project_root.mkdir()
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

    async def _fake_create_subprocess_exec(*_args, **_kwargs) -> _FakeProc:
        return _FakeProc()

    monkeypatch.setattr(ToolContext, "tool_ask", _capture_tool_ask)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_create_subprocess_exec)
    monkeypatch.setattr(Constants.PathConstants, "RipgrepPath", "rg")

    async def _run() -> None:
        await glob(pattern="*.py", path=external_dir.as_posix(), ctx=_make_ctx())
        await grep(pattern="needle", path=external_dir.as_posix(), ctx=_make_ctx())

    await Instance.provide(project_root.as_posix(), _run)

    expected_pattern = [f"{external_dir.as_posix()}/*"]
    assert calls == [
        {
            "permission": Constants.PermissionNames.GLOB,
            "patterns": expected_pattern,
            "always": expected_pattern,
        },
        {
            "permission": Constants.PermissionNames.GREP,
            "patterns": expected_pattern,
            "always": expected_pattern,
        },
    ]


@pytest.mark.asyncio
async def test_lsp_skips_permission_prompt_for_project_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "repo"
    file_path = project_root / "src" / "service.py"
    file_path.parent.mkdir(parents=True)
    file_path.write_text("def run():\n    return 1\n", encoding="utf-8")
    (project_root / ".git").mkdir()

    async def _noop_touch_file(*_args, **_kwargs) -> None:
        return None

    async def _has_clients(*_args, **_kwargs) -> bool:
        return True

    async def _document_symbol(*_args, **_kwargs) -> list[object]:
        return []

    async def _fail_tool_ask(*_args, **_kwargs) -> None:
        raise AssertionError("project LSP access should not trigger permission prompts")

    monkeypatch.setattr(ToolContext, "tool_ask", _fail_tool_ask)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.lsp.Lsp.touch_file", _noop_touch_file)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.lsp.Lsp.has_clients", _has_clients)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.lsp.Lsp.document_symbol", _document_symbol)

    async def _run() -> None:
        await lsp(
            ctx=_make_ctx(),
            operation=Operations.documentSymbol,
            path="src/service.py",
        )

    await Instance.provide(project_root.as_posix(), _run)


@pytest.mark.asyncio
async def test_agent_builtin_uses_coarse_permission_pattern(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "repo"
    project_root.mkdir()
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
            "metadata": dict(metadata or {}),
        })
        raise _StopPermissionFlow()

    monkeypatch.setattr(ToolContext, "tool_ask", _capture_tool_ask)

    async def _run() -> None:
        with pytest.raises(_StopPermissionFlow):
            await agent_tool(
                description="spawn teammate",
                prompt="hi",
                ctx=_make_ctx(),
                name="tester",
                team_name="demo",
            )
        with pytest.raises(_StopPermissionFlow):
            await agent_tool(
                description="spawn subagent",
                prompt="hi",
                ctx=_make_ctx(),
                subagent_type="researcher",
            )

    await Instance.provide(project_root.as_posix(), _run)

    assert calls[0]["permission"] == Constants.PermissionNames.AGENT
    assert calls[0]["patterns"] == ["*"]
    assert calls[0]["always"] == ["*"]
    first_metadata = cast(dict[str, object], calls[0]["metadata"])
    assert first_metadata["name"] == "tester"
    assert calls[1]["permission"] == Constants.PermissionNames.AGENT
    assert calls[1]["patterns"] == ["*"]
    assert calls[1]["always"] == ["*"]
    second_metadata = cast(dict[str, object], calls[1]["metadata"])
    assert second_metadata["subagent_type"] == "researcher"


@pytest.mark.asyncio
async def test_bash_uses_coarse_bash_permission_and_exact_external_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_user_config_dir(monkeypatch, tmp_path)
    project_root = tmp_path / "repo"
    external_file = tmp_path / "outside" / "note.txt"
    external_file.parent.mkdir(parents=True)
    external_file.write_text("demo", encoding="utf-8")
    project_root.mkdir()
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
        return _FakeProc(stdout=f"{external_file.as_posix()}\n".encode("utf-8"), returncode=0)

    monkeypatch.setattr(ToolContext, "tool_ask", _capture_tool_ask)
    monkeypatch.setattr(asyncio, "create_subprocess_shell", _fake_create_subprocess_shell)

    async def _run() -> None:
        with pytest.raises(_StopPermissionFlow):
            await bash(
                command=f'cat "{external_file.as_posix()}"',
                description="read external file",
                ctx=_make_ctx(),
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

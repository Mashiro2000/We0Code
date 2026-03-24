import asyncio

import pytest

from we0_agent.core.file.time import FileTime
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.mcp.builtins.read import read
from we0_agent.core.mcp.builtins.write import write


def _make_ctx(session_id: str = "session-1") -> ToolContext:
    return ToolContext(
        session_id=session_id,
        message_id="message-1",
        call_id="call-1",
        abort=asyncio.Event(),
        agent="main",
    )


@pytest.fixture(autouse=True)
def _reset_file_time_state() -> None:
    FileTime._read.clear()
    FileTime._locks.clear()


@pytest.mark.asyncio
async def test_read_empty_file_returns_success_and_records_read(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file_path = tmp_path / "empty.txt"
    file_path.write_text("", encoding="utf-8")

    async def _noop_touch_file(*_args, **_kwargs):
        return None

    async def _noop_tool_ask(*_args, **_kwargs):
        return None

    monkeypatch.setattr("we0_agent.core.mcp.builtins.read.Lsp.touch_file", _noop_touch_file)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.read.Instance.display_path", lambda path: path)
    monkeypatch.setattr(ToolContext, "tool_ask", _noop_tool_ask)

    result = await read(file_path.as_posix(), _make_ctx())

    assert result.content[0].text == "<file>\n\n(Empty file)\n</file>"
    assert FileTime.get("session-1", file_path.as_posix()) is not None


@pytest.mark.asyncio
async def test_write_allows_overwrite_after_reading_empty_file(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file_path = tmp_path / "empty.txt"
    file_path.write_text("", encoding="utf-8")

    async def _noop_touch_file(*_args, **_kwargs):
        return None

    async def _empty_diagnostics():
        return {}

    async def _noop_tool_ask(*_args, **_kwargs):
        return None

    monkeypatch.setattr("we0_agent.core.mcp.builtins.read.Lsp.touch_file", _noop_touch_file)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.write.Lsp.touch_file", _noop_touch_file)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.write.Lsp.diagnostics", _empty_diagnostics)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.read.Instance.display_path", lambda path: path)
    monkeypatch.setattr("we0_agent.core.mcp.builtins.write.Instance.display_path", lambda path: path)
    monkeypatch.setattr(ToolContext, "tool_ask", _noop_tool_ask)

    ctx = _make_ctx()
    await read(file_path.as_posix(), ctx)
    result = await write(file_path.as_posix(), "hello", ctx)

    assert result.content[0].text == "Wrote file successfully."
    assert file_path.read_text(encoding="utf-8") == "hello"

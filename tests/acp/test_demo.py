import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Callable, TypedDict

import acp
import pytest
from acp import resource_block, resource_link_block, text_block
from acp.agent.connection import AgentSideConnection
from acp.client.connection import ClientSideConnection
from acp.exceptions import RequestError
from acp.schema import (
    AllowedOutcome,
    AgentPlanUpdate,
    AgentMessageChunk,
    AgentThoughtChunk,
    SessionInfo as ACPClientSessionInfo,
    AvailableCommandsUpdate,
    ConfigOptionUpdate,
    CreateTerminalResponse,
    CurrentModeUpdate,
    EnvVariable,
    KillTerminalCommandResponse,
    McpServerStdio,
    ModelInfo,
    PermissionOption,
    ReadTextFileResponse,
    ReleaseTerminalResponse,
    RequestPermissionResponse,
    SessionInfoUpdate,
    SessionMode,
    SessionModeState,
    SessionModelState,
    TextContentBlock,
    TerminalOutputResponse,
    ToolCallUpdate,
    ToolCallProgress,
    ToolCallStart,
    UserMessageChunk,
    UsageUpdate,
    WaitForTerminalExitResponse,
    WriteTextFileResponse,
)
from fastmcp import FastMCP
from fastmcp.tools.tool import ToolResult
from mcp.types import TextContent

from we0_agent.acp.helpers import tool_call_snapshot, tool_content_items, tool_kind, tool_locations
from we0_agent.acp.mcp_adapter import bind_session_mcp_servers
from we0_agent.acp.server import DemoACPServer
from we0_agent.common.constants.constants import AgentMode, ChannelSource, Constants, ToolAccess, ToolAccessSource
from we0_agent.common.domain.entities.bus_message import (
    MessagePartDeltaPayload,
    MessagePartUpdatedPayload,
    MessageUpdatedPayload,
    SessionInfo,
    SessionInfoPayload,
    SessionTime,
)
from we0_agent.common.domain.entities.permission import PermissionToolRef
from we0_agent.common.domain.entities.todos import TodoInfo, TodoUpdateInput
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.mcp.mcp_config_loader import BuiltinMCPServer, EnhancedMCPConfig
from we0_agent.core.mcp.mcp_manager import MCPServerManager
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.mcp.builtins.tool_search import tool_search
from we0_agent.core.mcp.builtins.lsp import extract_lsp_locations
from we0_agent.core.permission.permission import PermissionNext, get_permission_state
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.helper.loop_helper import PromptInput
from we0_agent.core.session.message import (
    AssistantMessage,
    CompactionPart,
    FilePart,
    MessageModel,
    MessagePath,
    ReasoningPart,
    TextPart,
    TimeCreated,
    TimeCreatedCompleted,
    TimeRangeCompacted,
    TimeStart,
    TimeStartOnly,
    Tokens,
    ToolPart,
    ToolStateCompleted,
    ToolStatePending,
    ToolStateRunning,
    UserMessage,
)
from we0_agent.core.session.prompt import SessionPrompt
from we0_agent.core.session.session_config import SessionConfig
from we0_agent.core.session.session import MessageWithParts, Session
from we0_agent.core.session.task import TaskSession
from we0_agent.core.session.todo import TodoSession
from we0_agent.core.session.thinking_state import get_thinking_enabled, set_thinking_enabled
from we0_agent.core.session.tool_resolver import ToolResolver
from we0_agent.common.domain.entities.tasks import TaskCreateInput
from we0_agent.core.storage import db as storage_db
from we0_agent.core.storage.task_storage import TaskStorageState
from we0_agent.core.storage.todo_storage import TodoStorageState


class PermissionRequestRecord(TypedDict):
    options: list[PermissionOption]
    session_id: str
    tool_call: ToolCallUpdate


type SessionUpdate = (
    UserMessageChunk
    | AgentMessageChunk
    | AgentThoughtChunk
    | ToolCallStart
    | ToolCallProgress
    | AgentPlanUpdate
    | AvailableCommandsUpdate
    | CurrentModeUpdate
    | ConfigOptionUpdate
    | SessionInfoUpdate
    | UsageUpdate
)


@dataclass
class RuntimeStubStore:
    sessions: dict[str, SessionInfo] = field(default_factory=dict)
    fork_counter: int = 0


class RecordingClient:
    def __init__(self) -> None:
        self.agent: acp.Agent | None = None
        self.updates: list[tuple[str, SessionUpdate]] = []
        self.permission_requests: list[PermissionRequestRecord] = []
        self.extension_requests: list[tuple[str, dict[str, Any]]] = []
        self.read_text_file_calls: list[dict[str, Any]] = []
        self.write_text_file_calls: list[dict[str, Any]] = []
        self.create_terminal_calls: list[dict[str, Any]] = []
        self.terminal_output_calls: list[dict[str, Any]] = []
        self.wait_for_terminal_exit_calls: list[dict[str, Any]] = []
        self.release_terminal_calls: list[dict[str, Any]] = []
        self.kill_terminal_calls: list[dict[str, Any]] = []
        self.permission_response = RequestPermissionResponse(
            outcome=AllowedOutcome(option_id="once", outcome="selected"),
        )
        self.read_text_file_response = ReadTextFileResponse(content="")
        self.terminal_output_response = TerminalOutputResponse(output="", truncated=False)
        self.wait_for_terminal_exit_response = WaitForTerminalExitResponse(exit_code=0)

    async def session_update(
        self,
        session_id: str,
        update: SessionUpdate,
        **kwargs: Any,
    ) -> None:
        self.updates.append((session_id, update))

    async def request_permission(
        self,
        options: list[PermissionOption],
        session_id: str,
        tool_call: ToolCallUpdate,
        **kwargs: Any,
    ) -> RequestPermissionResponse:
        self.permission_requests.append({
            "options": options,
            "session_id": session_id,
            "tool_call": tool_call,
        })
        return self.permission_response

    async def write_text_file(
        self,
        content: str,
        path: str,
        session_id: str,
        **kwargs: Any,
    ) -> WriteTextFileResponse | None:
        self.write_text_file_calls.append({
            "content": content,
            "path": path,
            "session_id": session_id,
        })
        return WriteTextFileResponse()

    async def read_text_file(
        self,
        path: str,
        session_id: str,
        limit: int | None = None,
        line: int | None = None,
        **kwargs: Any,
    ) -> ReadTextFileResponse:
        self.read_text_file_calls.append({
            "path": path,
            "session_id": session_id,
            "limit": limit,
            "line": line,
        })
        return self.read_text_file_response

    async def create_terminal(
        self,
        command: str,
        session_id: str,
        args: list[str] | None = None,
        cwd: str | None = None,
        env: list[EnvVariable] | None = None,
        output_byte_limit: int | None = None,
        **kwargs: Any,
    ) -> CreateTerminalResponse:
        self.create_terminal_calls.append({
            "command": command,
            "session_id": session_id,
            "args": list(args or []),
            "cwd": cwd,
            "env": list(env or []),
            "output_byte_limit": output_byte_limit,
        })
        return CreateTerminalResponse(terminal_id="terminal-test")

    async def terminal_output(
        self,
        session_id: str,
        terminal_id: str,
        **kwargs: Any,
    ) -> TerminalOutputResponse:
        self.terminal_output_calls.append({
            "session_id": session_id,
            "terminal_id": terminal_id,
        })
        return self.terminal_output_response

    async def release_terminal(
        self,
        session_id: str,
        terminal_id: str,
        **kwargs: Any,
    ) -> ReleaseTerminalResponse | None:
        self.release_terminal_calls.append({
            "session_id": session_id,
            "terminal_id": terminal_id,
        })
        return ReleaseTerminalResponse()

    async def wait_for_terminal_exit(
        self,
        session_id: str,
        terminal_id: str,
        **kwargs: Any,
    ) -> WaitForTerminalExitResponse:
        self.wait_for_terminal_exit_calls.append({
            "session_id": session_id,
            "terminal_id": terminal_id,
        })
        return self.wait_for_terminal_exit_response

    async def kill_terminal(
        self,
        session_id: str,
        terminal_id: str,
        **kwargs: Any,
    ) -> KillTerminalCommandResponse | None:
        self.kill_terminal_calls.append({
            "session_id": session_id,
            "terminal_id": terminal_id,
        })
        return KillTerminalCommandResponse()

    async def ext_method(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.extension_requests.append((method, params))
        raise RequestError.method_not_found(method)

    async def ext_notification(self, method: str, params: dict[str, Any]) -> None:
        return None

    def on_connect(self, conn: acp.Agent) -> None:
        self.agent = conn


@pytest.fixture(autouse=True)
async def _dispose_instances() -> AsyncGenerator[None, None]:
    yield
    await Instance.dispose_all()
    MCPServerManager.reset()


@pytest.fixture
def runtime_stubs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> RuntimeStubStore:
    store = RuntimeStubStore()
    db_path = tmp_path / "acp-runtime.db"
    monkeypatch.setattr(storage_db, "_db_path", lambda: str(db_path))
    monkeypatch.setattr(TodoStorageState, "_base_dir", tmp_path / "todos")
    monkeypatch.setattr(TaskStorageState, "_base_dir", tmp_path / "tasks")
    monkeypatch.setattr(TaskStorageState, "_id_counters", {})

    async def _noop_bootstrap(self) -> None:
        await storage_db.init()

    async def _create_session(self) -> str:
        info = await _create_session_info(self)
        return info.id

    async def _create_session_info(self) -> SessionInfo:
        row = await Session.create(title="Stub Session")
        info = Session.from_row(row)
        store.sessions[info.id] = info
        return info

    async def _create_fork_session_info(self, parent_info: SessionInfo) -> SessionInfo:
        store.fork_counter += 1
        row = await Session.create(
            parent_id=parent_info.id,
            title=f"Fork of {parent_info.title}",
        )
        info = Session.from_row(row).model_copy(
            update={"permission": parent_info.permission}
        )
        store.sessions[info.id] = info
        return info

    async def _session_exists(self, session_id: str) -> bool:
        return session_id in store.sessions

    async def _get_session_info(self, session_id: str) -> SessionInfo | None:
        return store.sessions.get(session_id)

    async def _list_sessions(self) -> list[SessionInfo]:
        return sorted(store.sessions.values(), key=lambda info: info.time.updated, reverse=True)

    monkeypatch.setattr(DemoACPServer, "_bootstrap_project_runtime", _noop_bootstrap)
    monkeypatch.setattr(DemoACPServer, "_default_message_model", lambda self: MessageModel(provider_id="test", model_id="demo"))
    monkeypatch.setattr(DemoACPServer, "_create_runtime_session", _create_session)
    monkeypatch.setattr(DemoACPServer, "_create_runtime_session_info", _create_session_info)
    monkeypatch.setattr(DemoACPServer, "_create_runtime_fork_session_info", _create_fork_session_info)
    monkeypatch.setattr(DemoACPServer, "_session_exists", _session_exists)
    monkeypatch.setattr(DemoACPServer, "_get_runtime_session_info", _get_session_info)
    monkeypatch.setattr(DemoACPServer, "_list_runtime_sessions", _list_sessions)
    return store


@asynccontextmanager
async def connected_client(
    server: acp.Agent,
    client_impl: RecordingClient,
    *,
    use_unstable_protocol: bool = False,
    server_observers: list[Callable[[Any], Any]] | None = None,
) -> AsyncGenerator[ClientSideConnection, None]:
    accepted: asyncio.Future[tuple[asyncio.StreamReader, asyncio.StreamWriter]] = asyncio.get_running_loop().create_future()

    async def _handle_connection(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if not accepted.done():
            accepted.set_result((reader, writer))
            return
        writer.close()
        await writer.wait_closed()

    listener = await asyncio.start_server(_handle_connection, host="127.0.0.1", port=0)
    socket = listener.sockets[0]
    host, port = socket.getsockname()[:2]

    client_reader, client_writer = await asyncio.open_connection(host=host, port=port)
    server_reader, server_writer = await accepted

    agent_conn = AgentSideConnection(
        server,
        server_writer,
        server_reader,
        listening=False,
        observers=list(server_observers or []),
        use_unstable_protocol=use_unstable_protocol,
    )
    listen_task = asyncio.create_task(agent_conn.listen())
    client_conn = ClientSideConnection(
        client_impl,
        client_writer,
        client_reader,
        use_unstable_protocol=use_unstable_protocol,
    )

    try:
        yield client_conn
    finally:
        listener.close()
        if not client_writer.is_closing():
            client_writer.close()
        if not server_writer.is_closing():
            server_writer.close()
        with suppress(asyncio.TimeoutError, ConnectionError):
            await asyncio.wait_for(client_conn.close(), timeout=1)
        with suppress(asyncio.TimeoutError, ConnectionError):
            await asyncio.wait_for(agent_conn.close(), timeout=1)
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(listener.wait_closed(), timeout=1)
        with suppress(asyncio.TimeoutError, ConnectionError):
            await asyncio.wait_for(client_writer.wait_closed(), timeout=1)
        with suppress(asyncio.TimeoutError, ConnectionError):
            await asyncio.wait_for(server_writer.wait_closed(), timeout=1)
        listen_task.cancel()
        with suppress(asyncio.CancelledError, asyncio.TimeoutError):
            await asyncio.wait_for(listen_task, timeout=1)


async def _settle_background_updates() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


def _assistant_message(session_id: str, cwd: str, *, message_id: str = "assistant-1") -> AssistantMessage:
    return AssistantMessage(
        id=message_id,
        session_id=session_id,
        parent_id="user-1",
        provider_id="test",
        model_id="demo",
        agent="build",
        path=MessagePath(cwd=cwd, root=cwd),
        time=TimeCreatedCompleted(created=1),
    )


class _NoopProcessor:
    def part_from_tool_call(self, _call_id: str) -> None:
        return None


def _allow_all_permissions() -> None:
    state = get_permission_state()
    state["approved"].extend(PermissionNext.from_config({
        Constants.PermissionNames.ALL: "allow",
    }))


async def _resolve_and_execute_tool(
    *,
    server: DemoACPServer,
    cwd: str,
    session_id: str,
    tool_name: str,
    tool_input: dict[str, Any],
    source: ChannelSource = ChannelSource.ACP,
) -> tuple[list[str], Any]:
    async def _run() -> tuple[list[str], Any]:
        _allow_all_permissions()
        resolved = await ToolResolver.resolve(
            session_id=session_id,
            message_id="message-1",
            abort=asyncio.Event(),
            agent_name="build",
            messages=[],
            processor=_NoopProcessor(),
            provider_id="test",
            model_id="demo",
            mode=AgentMode.TUI,
            source=source,
        )
        tool_names = [
            tool["function"]["name"]
            for tool in (resolved.litellm_tools or [])
        ]
        result = await resolved.execute("call-1", tool_name, tool_input)
        return tool_names, result

    return await server._run_in_project(cwd, _run)


@pytest.mark.asyncio
async def test_initialize_returns_minimal_capabilities() -> None:
    server = DemoACPServer(response_delay_seconds=0)
    response = await server.initialize(protocol_version=1)

    assert response.protocol_version == 1
    assert response.agent_info is not None
    assert response.agent_info.name == "we0-agent"
    assert response.agent_capabilities is not None
    assert response.agent_capabilities.load_session is True
    assert response.agent_capabilities.mcp_capabilities is not None
    assert response.agent_capabilities.mcp_capabilities.http is True
    assert response.agent_capabilities.mcp_capabilities.sse is True
    assert response.agent_capabilities.prompt_capabilities is not None
    assert response.agent_capabilities.prompt_capabilities.image is True
    assert response.agent_capabilities.prompt_capabilities.audio is True
    assert response.agent_capabilities.prompt_capabilities.embedded_context is True
    assert response.agent_capabilities.session_capabilities is not None
    assert response.agent_capabilities.session_capabilities.list is not None
    assert response.agent_capabilities.session_capabilities.fork is not None
    assert response.agent_capabilities.session_capabilities.resume is not None
    assert response.agent_capabilities.field_meta is None


@pytest.mark.asyncio
async def test_list_sessions_returns_known_sessions(tmp_path, runtime_stubs) -> None:
    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    sessions = await server.list_sessions(cwd=str(tmp_path.resolve()))

    assert sessions.next_cursor is None
    assert [session.session_id for session in sessions.sessions] == [session_response.session_id]
    assert sessions.sessions[0].cwd == str(tmp_path.resolve())


@pytest.mark.asyncio
async def test_list_sessions_supports_cursor_pagination(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _list(self: DemoACPServer, *, cwd: str | None) -> list[ACPClientSessionInfo]:
        assert cwd is None
        return [
            ACPClientSessionInfo(
                session_id=f"session-{index}",
                cwd="/tmp/project",
                title=f"Session {index}",
                updated_at=f"2026-03-18T00:00:{index:02d}Z",
            )
            for index in range(55)
        ]

    monkeypatch.setattr(DemoACPServer, "_list_client_sessions", _list)

    server = DemoACPServer(response_delay_seconds=0)
    first_page = await server.list_sessions()
    second_page = await server.list_sessions(cursor=first_page.next_cursor)

    assert len(first_page.sessions) == 50
    assert first_page.next_cursor == "50"
    assert [session.session_id for session in first_page.sessions[:3]] == [
        "session-0",
        "session-1",
        "session-2",
    ]
    assert len(second_page.sessions) == 5
    assert second_page.next_cursor is None
    assert [session.session_id for session in second_page.sessions] == [
        "session-50",
        "session-51",
        "session-52",
        "session-53",
        "session-54",
    ]


@pytest.mark.asyncio
async def test_connected_client_can_call_unstable_list_sessions(
    tmp_path,
    runtime_stubs,
) -> None:
    client_impl = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)

    async with connected_client(server, client_impl, use_unstable_protocol=True) as client_conn:
        await client_conn.initialize(protocol_version=acp.PROTOCOL_VERSION)
        created = await client_conn.new_session(cwd=str(tmp_path.resolve()))
        sessions = await client_conn.list_sessions(cwd=str(tmp_path.resolve()))

    assert [session.session_id for session in sessions.sessions] == [created.session_id]


@pytest.mark.asyncio
async def test_new_session_response_is_sent_before_setup_updates(
    tmp_path,
    runtime_stubs,
) -> None:
    events: list[dict[str, Any]] = []

    def _observer(event: Any) -> None:
        if getattr(event.direction, "value", "") == "outgoing":
            events.append(event.message)

    client_impl = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)

    async with connected_client(
        server,
        client_impl,
        use_unstable_protocol=True,
        server_observers=[_observer],
    ) as client_conn:
        await client_conn.initialize(protocol_version=acp.PROTOCOL_VERSION)
        events.clear()
        await client_conn.new_session(cwd=str(tmp_path.resolve()))
        await _settle_background_updates()

    assert events
    assert "result" in events[0]
    assert all(message.get("method") == "session/update" for message in events[1:])


@pytest.mark.asyncio
async def test_list_sessions_reads_persisted_runtime_metadata(tmp_path, runtime_stubs: RuntimeStubStore) -> None:
    cwd = str(tmp_path.resolve())
    server = DemoACPServer(response_delay_seconds=0)
    session_response = await server.new_session(cwd=cwd)

    runtime_stubs.sessions[session_response.session_id] = runtime_stubs.sessions[session_response.session_id].model_copy(
        update={
            "title": "Persisted chat",
            "time": SessionTime(created=1, updated=2),
        }
    )

    refreshed_server = DemoACPServer(response_delay_seconds=0)
    sessions = await refreshed_server.list_sessions(cwd=cwd)

    assert [session.session_id for session in sessions.sessions] == [session_response.session_id]
    assert sessions.sessions[0].cwd == cwd
    assert sessions.sessions[0].title == "Persisted chat"
    assert sessions.sessions[0].updated_at is not None


@pytest.mark.asyncio
async def test_load_session_restores_persisted_session_directory(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs: RuntimeStubStore,
) -> None:
    cwd = str(tmp_path.resolve())
    resumed_cwd = tmp_path / "worktree"
    resumed_cwd.mkdir()

    server = DemoACPServer(response_delay_seconds=0)
    session_response = await server.new_session(cwd=cwd)

    runtime_stubs.sessions[session_response.session_id] = runtime_stubs.sessions[session_response.session_id].model_copy(
        update={
            "directory": str(resumed_cwd.resolve()),
            "time": SessionTime(created=1, updated=2),
        }
    )

    seen_cwds: list[str] = []

    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        seen_cwds.append(Instance.directory())
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        assistant.finish = "stop"
        assistant.time.completed = 1
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    resumed_server = DemoACPServer(response_delay_seconds=0)
    resumed_server.on_connect(RecordingClient())
    loaded = await resumed_server.load_session(cwd=cwd, session_id=session_response.session_id)

    assert loaded is not None

    prompt_response = await resumed_server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("resume here")],
    )

    assert prompt_response.stop_reason == "end_turn"
    assert seen_cwds == [str(resumed_cwd.resolve())]


@pytest.mark.asyncio
async def test_load_session_replays_history_updates(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    cwd = str(tmp_path.resolve())
    bootstrap_server = DemoACPServer(response_delay_seconds=0)
    created = await bootstrap_server.new_session(cwd=cwd)

    history = [
        MessageWithParts(
            info=UserMessage(
                id="user-1",
                session_id=created.session_id,
                agent="build",
                model=MessageModel(provider_id="test", model_id="demo"),
                time=TimeCreated(created=1),
            ),
            parts=[
                TextPart(
                    id="user-text-1",
                    message_id="user-1",
                    session_id=created.session_id,
                    text="hello from history",
                    time=TimeStart(start=1, end=1),
                )
            ],
        ),
        MessageWithParts(
            info=AssistantMessage(
                id="assistant-1",
                session_id=created.session_id,
                parent_id="user-1",
                provider_id="test",
                model_id="demo",
                agent="build",
                path=MessagePath(cwd=cwd, root=cwd),
                time=TimeCreatedCompleted(created=2, completed=3),
            ),
            parts=[
                ReasoningPart(
                    id="reasoning-1",
                    message_id="assistant-1",
                    session_id=created.session_id,
                    text="thinking",
                    time=TimeStart(start=2, end=2),
                ),
                TextPart(
                    id="assistant-text-1",
                    message_id="assistant-1",
                    session_id=created.session_id,
                    text="history reply",
                    time=TimeStart(start=3, end=3),
                ),
                ToolPart(
                    id="tool-1",
                    message_id="assistant-1",
                    session_id=created.session_id,
                    call_id="call-1",
                    tool="Read",
                    state=ToolStateCompleted(
                        input={"filepath": "/tmp/demo.txt"},
                        output="file body",
                        title="Read demo.txt",
                        time=TimeRangeCompacted(start=4, end=5),
                    ),
                ),
            ],
        ),
    ]

    async def _stream(self: DemoACPServer, session_id: str) -> list[MessageWithParts]:
        assert session_id == created.session_id
        return history

    monkeypatch.setattr(DemoACPServer, "_stream_runtime_session_messages", _stream)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)

    loaded = await server.load_session(cwd=cwd, session_id=created.session_id)

    assert loaded is not None
    replay_updates = [
        update for _, update in client.updates
        if isinstance(update, (UserMessageChunk, AgentMessageChunk, AgentThoughtChunk, ToolCallStart))
    ]

    assert len(replay_updates) == 4
    assert isinstance(replay_updates[0], UserMessageChunk)
    assert replay_updates[0].content.text == "hello from history"
    assert isinstance(replay_updates[1], AgentThoughtChunk)
    assert replay_updates[1].content.text == "thinking"
    assert isinstance(replay_updates[2], AgentMessageChunk)
    assert replay_updates[2].content.text == "history reply"
    assert isinstance(replay_updates[3], ToolCallStart)
    assert replay_updates[3].title == "Read demo.txt"
    assert replay_updates[3].status == "completed"


@pytest.mark.asyncio
async def test_load_session_replays_synthetic_team_messages(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    cwd = str(tmp_path.resolve())
    bootstrap_server = DemoACPServer(response_delay_seconds=0)
    created = await bootstrap_server.new_session(cwd=cwd)

    history = [
        MessageWithParts(
            info=UserMessage(
                id="user-team-1",
                session_id=created.session_id,
                agent="build",
                model=MessageModel(provider_id="test", model_id="demo"),
                time=TimeCreated(created=1),
            ),
            parts=[
                TextPart(
                    id="user-team-text-1",
                    message_id="user-team-1",
                    session_id=created.session_id,
                    text=(
                        '<teammate-message teammate_id="alice" summary="Alice update">\n'
                        "Need review on task #2.\n"
                        "</teammate-message>\n\n"
                        '<teammate-message teammate_id="bob">\n'
                        "Plan approved.\n"
                        "</teammate-message>"
                    ),
                    synthetic=True,
                    metadata={"source": "team_message"},
                    time=TimeStart(start=1, end=1),
                )
            ],
        ),
    ]

    async def _stream(self: DemoACPServer, session_id: str) -> list[MessageWithParts]:
        assert session_id == created.session_id
        return history

    monkeypatch.setattr(DemoACPServer, "_stream_runtime_session_messages", _stream)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)

    loaded = await server.load_session(cwd=cwd, session_id=created.session_id)

    assert loaded is not None
    replay_updates = [
        update for _, update in client.updates
        if isinstance(update, UserMessageChunk)
    ]

    assert len(replay_updates) == 2
    assert replay_updates[0].content.text == "@alice · Alice update\nNeed review on task #2."
    assert replay_updates[1].content.text == "@bob\nPlan approved."


@pytest.mark.asyncio
async def test_load_session_suppresses_assistant_summary_for_team_message_turn(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    cwd = str(tmp_path.resolve())
    bootstrap_server = DemoACPServer(response_delay_seconds=0)
    created = await bootstrap_server.new_session(cwd=cwd)

    history = [
        MessageWithParts(
            info=UserMessage(
                id="user-team-1",
                session_id=created.session_id,
                agent="build",
                model=MessageModel(provider_id="test", model_id="demo"),
                time=TimeCreated(created=1),
                variant="team_message",
            ),
            parts=[
                TextPart(
                    id="user-team-text-1",
                    message_id="user-team-1",
                    session_id=created.session_id,
                    text=(
                        '<teammate-message teammate_id="tester" summary="发送 zxcv 给 team-lead">\n'
                        "zxcv\n"
                        "</teammate-message>"
                    ),
                    synthetic=True,
                    metadata={"source": "team_message"},
                    time=TimeStart(start=1, end=1),
                )
            ],
        ),
        MessageWithParts(
            info=AssistantMessage(
                id="assistant-team-1",
                session_id=created.session_id,
                time=TimeCreatedCompleted(created=2, completed=2),
                parent_id="user-team-1",
                model_id="demo",
                provider_id="test",
                agent="build",
                path=MessagePath(cwd=cwd, root=cwd),
                finish="stop",
            ),
            parts=[
                TextPart(
                    id="assistant-team-text-1",
                    message_id="assistant-team-1",
                    session_id=created.session_id,
                    text="`tester` 已发来消息：`zxcv`，反向通信测试成功。",
                    time=TimeStart(start=2, end=2),
                ),
            ],
        ),
    ]

    async def _stream(self: DemoACPServer, session_id: str) -> list[MessageWithParts]:
        assert session_id == created.session_id
        return history

    monkeypatch.setattr(DemoACPServer, "_stream_runtime_session_messages", _stream)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)

    loaded = await server.load_session(cwd=cwd, session_id=created.session_id)

    assert loaded is not None
    user_updates = [
        update for _, update in client.updates
        if isinstance(update, UserMessageChunk)
    ]
    agent_updates = [
        update for _, update in client.updates
        if isinstance(update, AgentMessageChunk)
    ]

    assert len(user_updates) == 1
    assert user_updates[0].content.text == "@tester · 发送 zxcv 给 team-lead\nzxcv"
    assert agent_updates == []


@pytest.mark.asyncio
async def test_load_session_recovers_team_runtime(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cwd = str(tmp_path.resolve())
    seen: list[str] = []

    async def _fake_run_in_project(self: DemoACPServer, _cwd: str, fn):
        result = fn()
        if asyncio.iscoroutine(result):
            return await result
        return result

    async def _fake_get_runtime_session_info(self: DemoACPServer, session_id: str) -> SessionInfo | None:
        return SessionInfo(
            id=session_id,
            slug="resume-demo",
            project_id="project-1",
            directory=cwd,
            parent_id=None,
            title="session",
            version="1.0.0",
            time=SessionTime(created=1, updated=1),
        )

    async def _fake_load_runtime_session_config(
        self: DemoACPServer,
        _session_id: str,
    ) -> SessionConfig:
        return SessionConfig(
            model=MessageModel(provider_id="test", model_id="demo"),
        )

    async def _fake_effective_mode(self: DemoACPServer, _cwd: str, _session_id: str) -> str:
        return "default"

    async def _fake_configure_session_mcp(self: DemoACPServer, *_args, **_kwargs) -> None:
        return None

    async def _fake_replay(self: DemoACPServer, _session) -> None:
        return None

    async def _fake_state_payload(self: DemoACPServer, _session):
        return (
            [],
            SessionModelState(
                current_model_id="test:demo",
                available_models=[ModelInfo(model_id="test:demo", name="Demo")],
            ),
            SessionModeState(
                current_mode_id="default",
                available_modes=[SessionMode(id="default", name="Default")],
            ),
        )

    async def _fake_recover(session_id: str) -> bool:
        seen.append(session_id)
        return True

    monkeypatch.setattr(DemoACPServer, "_run_in_project", _fake_run_in_project)
    monkeypatch.setattr(DemoACPServer, "_get_runtime_session_info", _fake_get_runtime_session_info)
    monkeypatch.setattr(DemoACPServer, "_load_runtime_session_config", _fake_load_runtime_session_config)
    monkeypatch.setattr(DemoACPServer, "_effective_session_mode", _fake_effective_mode)
    monkeypatch.setattr(DemoACPServer, "_configure_session_mcp", _fake_configure_session_mcp)
    monkeypatch.setattr(DemoACPServer, "_replay_session_history", _fake_replay)
    monkeypatch.setattr(DemoACPServer, "_session_state_payload", _fake_state_payload)
    monkeypatch.setattr("we0_agent.acp.server.TeamRuntimeRecovery.recover_for_session", _fake_recover)

    server = DemoACPServer(response_delay_seconds=0)
    loaded = await server.load_session(cwd=cwd, session_id="session-recover")

    assert loaded is not None
    assert seen == ["session-recover"]


@pytest.mark.asyncio
async def test_load_session_replay_respects_reasoning_visibility(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    cwd = str(tmp_path.resolve())
    bootstrap_server = DemoACPServer(response_delay_seconds=0)
    created = await bootstrap_server.new_session(cwd=cwd)

    history = [
        MessageWithParts(
            info=AssistantMessage(
                id="assistant-1",
                session_id=created.session_id,
                parent_id="user-1",
                provider_id="test",
                model_id="demo",
                agent="build",
                path=MessagePath(cwd=cwd, root=cwd),
                time=TimeCreatedCompleted(created=2, completed=3),
            ),
            parts=[
                ReasoningPart(
                    id="reasoning-1",
                    message_id="assistant-1",
                    session_id=created.session_id,
                    text="hidden history reasoning",
                    time=TimeStart(start=2, end=2),
                ),
                TextPart(
                    id="assistant-text-1",
                    message_id="assistant-1",
                    session_id=created.session_id,
                    text="visible history reply",
                    time=TimeStart(start=3, end=3),
                ),
            ],
        ),
    ]

    async def _stream(self: DemoACPServer, session_id: str) -> list[MessageWithParts]:
        assert session_id == created.session_id
        return history

    monkeypatch.setattr(DemoACPServer, "_stream_runtime_session_messages", _stream)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    await server.load_session(cwd=cwd, session_id=created.session_id)
    client.updates.clear()

    await server.set_config_option(
        config_id="reasoning_visibility",
        session_id=created.session_id,
        value="hide",
    )
    await server.load_session(cwd=cwd, session_id=created.session_id)

    assert not any(isinstance(update, AgentThoughtChunk) for _, update in client.updates)
    assert any(
        isinstance(update, AgentMessageChunk) and update.content.text == "visible history reply"
        for _, update in client.updates
    )


@pytest.mark.asyncio
async def test_new_session_binds_acp_mcp_servers(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    captured: list[tuple[str, list[McpServerStdio]]] = []

    async def _bind(session_id: str, servers: list[McpServerStdio]) -> None:
        captured.append((session_id, list(servers)))

    monkeypatch.setattr("we0_agent.acp.server.bind_session_mcp_servers", _bind)

    server = DemoACPServer(response_delay_seconds=0)
    mcp_server = McpServerStdio(name="demo", command="uvx", args=["foo"], env=[])

    session_response = await server.new_session(
        cwd=str(tmp_path.resolve()),
        mcp_servers=[mcp_server],
    )

    assert captured == [(session_response.session_id, [mcp_server])]


@pytest.mark.asyncio
async def test_new_session_returns_model_state(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    seen_models: list[MessageModel] = []
    expected_state = SessionModelState(
        current_model_id="test:demo",
        available_models=[ModelInfo(model_id="test:demo", name="Demo")],
    )

    def _model_state(self: DemoACPServer, current_model: MessageModel) -> SessionModelState:
        seen_models.append(current_model)
        return expected_state

    monkeypatch.setattr(DemoACPServer, "_session_model_state", _model_state)

    server = DemoACPServer(response_delay_seconds=0)
    response = await server.new_session(cwd=str(tmp_path.resolve()))

    assert response.models == expected_state
    assert seen_models == [MessageModel(provider_id="test", model_id="demo")]


@pytest.mark.asyncio
async def test_new_session_returns_mode_state_and_emits_available_commands(
    tmp_path,
    runtime_stubs,
) -> None:
    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)

    response = await server.new_session(cwd=str(tmp_path.resolve()))
    await _settle_background_updates()

    assert response.modes is not None
    assert response.modes.current_mode_id == "build"
    assert [mode.id for mode in response.modes.available_modes] == ["build", "plan"]

    available_updates = [
        update for _, update in client.updates if isinstance(update, AvailableCommandsUpdate)
    ]
    mode_updates = [
        update for _, update in client.updates if isinstance(update, CurrentModeUpdate)
    ]

    assert available_updates
    assert [command.name for command in available_updates[-1].available_commands] == [
        "compact",
        "help",
        "mode",
        "model",
        "thinking",
        "init",
        "todos",
    ]
    assert mode_updates
    assert mode_updates[-1].current_mode_id == "build"


@pytest.mark.asyncio
async def test_markdown_command_executes_rendered_prompt_with_overrides(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    monkeypatch.setattr(
        Constants.PathConstants,
        "We0clawDir",
        str(tmp_path / ".we0claw-global"),
    )
    command_dir = tmp_path / ".we0claw" / "commands" / "review"
    command_dir.mkdir(parents=True)
    (command_dir / "component.md").write_text(
        "\n".join([
            "---",
            "description: Review component",
            "agent: build",
            "model: openai/gpt-5",
            "---",
            "",
            "Review $1 in $2",
        ]),
        encoding="utf-8",
    )

    seen_inputs: list[PromptInput] = []

    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        seen_inputs.append(prompt_input)
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        assistant.agent = prompt_input.agent or "build"
        assistant.provider_id = prompt_input.model.provider_id if prompt_input.model else "openai"
        assistant.model_id = prompt_input.model.model_id if prompt_input.model else "gpt-5"
        assistant.finish = "stop"
        assistant.time.completed = 1
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))
    await _settle_background_updates()

    available_updates = [
        update for _, update in client.updates if isinstance(update, AvailableCommandsUpdate)
    ]
    assert available_updates
    assert "review/component" in [
        command.name for command in available_updates[-1].available_commands
    ]

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("/review/component Button src/components extra")],
    )

    assert prompt_response.stop_reason == "end_turn"
    assert len(seen_inputs) == 1
    assert seen_inputs[0].agent == "build"
    assert seen_inputs[0].model == MessageModel(provider_id="openai", model_id="gpt-5")
    assert [
        part.text for part in seen_inputs[0].parts if isinstance(part, TextPart)
    ] == ["Review Button in src/components extra"]


@pytest.mark.asyncio
async def test_new_session_returns_default_config_options(
    tmp_path,
    runtime_stubs,
) -> None:
    project_root = str(tmp_path.resolve())
    set_thinking_enabled(False, project_root=project_root, persist=False)
    server = DemoACPServer(response_delay_seconds=0)
    response = await server.new_session(cwd=project_root)
    payload = response.model_dump(mode="json", by_alias=True)
    config_options = payload["configOptions"]

    values = {
        item["id"]: item["currentValue"]
        for item in config_options
    }

    assert values == {
        "mode": "build",
        "model": "test:demo",
        "thinking_mode": "off",
        "permission_mode": "ask",
        "reasoning_visibility": "show",
        "usage_updates": "on",
    }


@pytest.mark.asyncio
async def test_load_session_emits_plan_update_from_tasks(
    tmp_path,
    runtime_stubs,
) -> None:
    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    await TodoSession.update(TodoUpdateInput(session_id=session_response.session_id, todos=[]))
    await TaskStorageState.delete_list(session_response.session_id)
    await TaskSession.create(TaskCreateInput(
        list_id=session_response.session_id,
        subject="Investigate ACP plan updates",
        description="Map stored tasks into ACP plan entries.",
    ))
    client.updates.clear()

    loaded = await server.load_session(
        cwd=str(tmp_path.resolve()),
        session_id=session_response.session_id,
    )
    await _settle_background_updates()

    plan_updates = [
        update.model_dump(mode="json", by_alias=True)
        for _, update in client.updates
        if isinstance(update, AgentPlanUpdate)
    ]

    assert loaded is not None
    assert plan_updates
    assert len(plan_updates[-1]["entries"]) == 1
    assert plan_updates[-1]["entries"][0]["content"].endswith("Investigate ACP plan updates")
    assert plan_updates[-1]["entries"][0]["priority"] == "medium"
    assert plan_updates[-1]["entries"][0]["status"] == "pending"

    await TaskStorageState.delete_list(session_response.session_id)


@pytest.mark.asyncio
async def test_load_session_reuses_existing_acp_mcp_servers_when_omitted(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    captured: list[tuple[str, list[McpServerStdio]]] = []

    async def _bind(session_id: str, servers: list[McpServerStdio]) -> None:
        captured.append((session_id, list(servers)))

    monkeypatch.setattr("we0_agent.acp.server.bind_session_mcp_servers", _bind)

    server = DemoACPServer(response_delay_seconds=0)
    mcp_server = McpServerStdio(name="demo", command="uvx", args=["foo"], env=[])

    session_response = await server.new_session(
        cwd=str(tmp_path.resolve()),
        mcp_servers=[mcp_server],
    )
    loaded = await server.load_session(
        cwd=str(tmp_path.resolve()),
        session_id=session_response.session_id,
    )

    assert loaded is not None
    assert captured == [
        (session_response.session_id, [mcp_server]),
        (session_response.session_id, [mcp_server]),
    ]


@pytest.mark.asyncio
async def test_fork_session_inherits_parent_session_state(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs: RuntimeStubStore,
) -> None:
    captured: list[tuple[str, list[McpServerStdio]]] = []

    async def _bind(session_id: str, servers: list[McpServerStdio]) -> None:
        captured.append((session_id, list(servers)))

    def _resolve_model(self: DemoACPServer, model_id: str) -> MessageModel:
        assert model_id == "custom:alt-model"
        return MessageModel(provider_id="custom", model_id="alt-model")

    monkeypatch.setattr("we0_agent.acp.server.bind_session_mcp_servers", _bind)
    monkeypatch.setattr(DemoACPServer, "_resolve_message_model", _resolve_model)

    server = DemoACPServer(response_delay_seconds=0)
    client = RecordingClient()
    server.on_connect(client)
    mcp_server = McpServerStdio(name="demo", command="uvx", args=["foo"], env=[])

    parent = await server.new_session(
        cwd=str(tmp_path.resolve()),
        mcp_servers=[mcp_server],
    )
    await server.set_session_model(
        session_id=parent.session_id,
        model_id="custom:alt-model",
    )
    await server.set_session_mode(
        session_id=parent.session_id,
        mode_id="plan",
    )
    await server.set_config_option(
        config_id="reasoning_visibility",
        session_id=parent.session_id,
        value="hide",
    )

    forked = await server.fork_session(
        cwd=str(tmp_path.resolve()),
        session_id=parent.session_id,
    )

    assert forked.session_id != parent.session_id
    assert runtime_stubs.sessions[forked.session_id].parent_id == parent.session_id
    assert runtime_stubs.sessions[forked.session_id].title == "Fork of Stub Session"
    assert forked.models is not None
    assert forked.models.current_model_id == "custom:alt-model"
    assert forked.modes is not None
    assert forked.modes.current_mode_id == "plan"
    assert {
        item["id"]: item["currentValue"]
        for item in forked.model_dump(mode="json", by_alias=True)["configOptions"]
    }["reasoning_visibility"] == "hide"
    assert captured == [
        (parent.session_id, [mcp_server]),
        (forked.session_id, [mcp_server]),
    ]


@pytest.mark.asyncio
async def test_set_config_option_emits_config_option_update(
    tmp_path,
    runtime_stubs,
) -> None:
    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    response = await server.set_config_option(
        config_id="reasoning_visibility",
        session_id=session_response.session_id,
        value="hide",
    )

    updates = [
        update.model_dump(mode="json", by_alias=True)
        for _, update in client.updates
        if isinstance(update, ConfigOptionUpdate)
    ]

    assert response is not None
    assert len(updates) == 1
    assert {
        item["id"]: item["currentValue"]
        for item in updates[0]["configOptions"]
    }["reasoning_visibility"] == "hide"


@pytest.mark.asyncio
async def test_set_config_option_supports_thinking_mode_selector(
    tmp_path,
    runtime_stubs,
) -> None:
    project_root = str(tmp_path.resolve())
    set_thinking_enabled(False, project_root=project_root, persist=False)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=project_root)
    client.updates.clear()

    try:
        response = await server.set_config_option(
            config_id="thinking_mode",
            session_id=session_response.session_id,
            value="on",
        )

        config_updates = [
            update.model_dump(mode="json", by_alias=True)
            for _, update in client.updates
            if isinstance(update, ConfigOptionUpdate)
        ]

        assert response is not None
        assert (await Session.get_config(session_response.session_id)).thinking_enabled is True
        assert {
            item["id"]: item["currentValue"]
            for item in response.model_dump(mode="json", by_alias=True)["configOptions"]
        }["thinking_mode"] == "on"
        assert {
            item["id"]: item["currentValue"]
            for item in config_updates[-1]["configOptions"]
    }["thinking_mode"] == "on"
    finally:
        set_thinking_enabled(False, project_root=project_root, persist=False)


@pytest.mark.asyncio
async def test_set_config_option_supports_mode_selector(
    tmp_path,
    runtime_stubs,
) -> None:
    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))
    client.updates.clear()

    response = await server.set_config_option(
        config_id="mode",
        session_id=session_response.session_id,
        value="plan",
    )

    mode_updates = [
        update for _, update in client.updates if isinstance(update, CurrentModeUpdate)
    ]
    available_updates = [
        update for _, update in client.updates if isinstance(update, AvailableCommandsUpdate)
    ]
    config_updates = [
        update.model_dump(mode="json", by_alias=True)
        for _, update in client.updates
        if isinstance(update, ConfigOptionUpdate)
    ]

    assert response is not None
    assert {
        item["id"]: item["currentValue"]
        for item in response.model_dump(mode="json", by_alias=True)["configOptions"]
    }["mode"] == "plan"
    assert mode_updates[-1].current_mode_id == "plan"
    assert available_updates
    assert {
        item["id"]: item["currentValue"]
        for item in config_updates[-1]["configOptions"]
    }["mode"] == "plan"


@pytest.mark.asyncio
async def test_set_config_option_supports_model_selector(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    def _resolve_model(self: DemoACPServer, model_id: str) -> MessageModel:
        assert model_id == "custom:alt-model"
        return MessageModel(provider_id="custom", model_id="alt-model")

    monkeypatch.setattr(DemoACPServer, "_resolve_message_model", _resolve_model)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))
    client.updates.clear()

    response = await server.set_config_option(
        config_id="model",
        session_id=session_response.session_id,
        value="custom:alt-model",
    )

    config_updates = [
        update.model_dump(mode="json", by_alias=True)
        for _, update in client.updates
        if isinstance(update, ConfigOptionUpdate)
    ]

    assert response is not None
    assert {
        item["id"]: item["currentValue"]
        for item in response.model_dump(mode="json", by_alias=True)["configOptions"]
    }["model"] == "custom:alt-model"
    assert {
        item["id"]: item["currentValue"]
        for item in config_updates[-1]["configOptions"]
    }["model"] == "custom:alt-model"


@pytest.mark.asyncio
async def test_set_session_model_updates_following_prompt(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    seen_models: list[MessageModel] = []

    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        seen_models.append(prompt_input.model or MessageModel(provider_id="", model_id=""))
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        assistant.provider_id = "custom"
        assistant.model_id = "alt-model"
        assistant.finish = "stop"
        assistant.time.completed = 1
        return MessageWithParts(info=assistant, parts=[])

    def _resolve_model(self: DemoACPServer, model_id: str) -> MessageModel:
        assert model_id == "custom:alt-model"
        return MessageModel(provider_id="custom", model_id="alt-model")

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)
    monkeypatch.setattr(DemoACPServer, "_resolve_message_model", _resolve_model)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    await server.set_session_model(
        session_id=session_response.session_id,
        model_id="custom:alt-model",
    )
    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("use custom model")],
    )
    config_updates = [
        update.model_dump(mode="json", by_alias=True)
        for _, update in client.updates
        if isinstance(update, ConfigOptionUpdate)
    ]

    assert prompt_response.stop_reason == "end_turn"
    assert seen_models == [MessageModel(provider_id="custom", model_id="alt-model")]
    assert {
        item["id"]: item["currentValue"]
        for item in config_updates[-1]["configOptions"]
    }["model"] == "custom:alt-model"


@pytest.mark.asyncio
async def test_set_session_mode_updates_following_prompt(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    seen_agents: list[str | None] = []

    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        seen_agents.append(prompt_input.agent)
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        assistant.agent = prompt_input.agent or "build"
        assistant.finish = "stop"
        assistant.time.completed = 1
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    await server.set_session_mode(
        session_id=session_response.session_id,
        mode_id="plan",
    )
    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("make a rollout plan")],
    )

    mode_updates = [
        update for _, update in client.updates if isinstance(update, CurrentModeUpdate)
    ]
    config_updates = [
        update.model_dump(mode="json", by_alias=True)
        for _, update in client.updates
        if isinstance(update, ConfigOptionUpdate)
    ]

    assert prompt_response.stop_reason == "end_turn"
    assert seen_agents == ["plan"]
    assert mode_updates[-1].current_mode_id == "plan"
    assert {
        item["id"]: item["currentValue"]
        for item in config_updates[-1]["configOptions"]
    }["mode"] == "plan"


@pytest.mark.asyncio
async def test_help_command_emits_agent_help_without_runtime_prompt(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    async def _unexpected_prompt(_prompt_input: PromptInput) -> MessageWithParts:
        raise AssertionError("runtime prompt should not be called for /help")

    monkeypatch.setattr(SessionPrompt, "prompt", _unexpected_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("/help")],
    )

    agent_text = "".join(
        update.content.text
        for _, update in client.updates
        if isinstance(update, AgentMessageChunk) and isinstance(update.content, TextContentBlock)
    )

    assert prompt_response.stop_reason == "end_turn"
    assert "Available ACP commands" in agent_text
    assert "/compact" in agent_text
    assert "/mode" in agent_text
    assert "/model" in agent_text
    assert "/thinking" in agent_text
    assert "/init" in agent_text
    assert "/todos" in agent_text


@pytest.mark.asyncio
async def test_mode_command_lists_available_modes_without_runtime_prompt(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    async def _unexpected_prompt(_prompt_input: PromptInput) -> MessageWithParts:
        raise AssertionError("runtime prompt should not be called for /mode")

    monkeypatch.setattr(SessionPrompt, "prompt", _unexpected_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("/mode")],
    )

    agent_text = "".join(
        update.content.text
        for _, update in client.updates
        if isinstance(update, AgentMessageChunk) and isinstance(update.content, TextContentBlock)
    )

    assert prompt_response.stop_reason == "end_turn"
    assert "Current mode: build" in agent_text
    assert "Available modes:" in agent_text
    assert "- build" in agent_text
    assert "- plan" in agent_text


@pytest.mark.asyncio
async def test_mode_command_switches_mode_and_emits_updates(
    tmp_path,
    runtime_stubs,
) -> None:
    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))
    client.updates.clear()

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("/mode plan")],
    )

    agent_text = "".join(
        update.content.text
        for _, update in client.updates
        if isinstance(update, AgentMessageChunk) and isinstance(update.content, TextContentBlock)
    )
    mode_updates = [
        update for _, update in client.updates if isinstance(update, CurrentModeUpdate)
    ]

    assert prompt_response.stop_reason == "end_turn"
    assert "Switched to mode `plan`." in agent_text
    assert mode_updates[-1].current_mode_id == "plan"


@pytest.mark.asyncio
async def test_model_command_lists_available_models_without_runtime_prompt(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    async def _unexpected_prompt(_prompt_input: PromptInput) -> MessageWithParts:
        raise AssertionError("runtime prompt should not be called for /model")

    monkeypatch.setattr(SessionPrompt, "prompt", _unexpected_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("/model")],
    )

    agent_text = "".join(
        update.content.text
        for _, update in client.updates
        if isinstance(update, AgentMessageChunk) and isinstance(update.content, TextContentBlock)
    )

    assert prompt_response.stop_reason == "end_turn"
    assert "Current model: test:demo" in agent_text
    assert "Available models:" in agent_text
    assert "- test:demo" in agent_text


@pytest.mark.asyncio
async def test_thinking_command_lists_current_mode_without_runtime_prompt(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    async def _unexpected_prompt(_prompt_input: PromptInput) -> MessageWithParts:
        raise AssertionError("runtime prompt should not be called for /thinking")

    monkeypatch.setattr(SessionPrompt, "prompt", _unexpected_prompt)
    project_root = str(tmp_path.resolve())
    set_thinking_enabled(False, project_root=project_root, persist=False)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=project_root)

    try:
        prompt_response = await server.prompt(
            session_id=session_response.session_id,
            prompt=[text_block("/thinking")],
        )
    finally:
        set_thinking_enabled(False, project_root=project_root, persist=False)

    agent_text = "".join(
        update.content.text
        for _, update in client.updates
        if isinstance(update, AgentMessageChunk) and isinstance(update.content, TextContentBlock)
    )

    assert prompt_response.stop_reason == "end_turn"
    assert "Current thinking mode: off" in agent_text
    assert "Use /thinking on to enable thinking mode." in agent_text
    assert "Use /thinking off to disable thinking mode." in agent_text


@pytest.mark.asyncio
async def test_thinking_command_switches_mode_and_emits_updates(
    tmp_path,
    runtime_stubs,
) -> None:
    project_root = str(tmp_path.resolve())
    set_thinking_enabled(False, project_root=project_root, persist=False)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=project_root)
    client.updates.clear()

    try:
        prompt_response = await server.prompt(
            session_id=session_response.session_id,
            prompt=[text_block("/thinking on")],
        )
    finally:
        set_thinking_enabled(False, project_root=project_root, persist=False)

    agent_text = "".join(
        update.content.text
        for _, update in client.updates
        if isinstance(update, AgentMessageChunk) and isinstance(update.content, TextContentBlock)
    )
    config_updates = [
        update.model_dump(mode="json", by_alias=True)
        for _, update in client.updates
        if isinstance(update, ConfigOptionUpdate)
    ]

    assert prompt_response.stop_reason == "end_turn"
    assert "Switched thinking mode to `on`." in agent_text
    assert {
        item["id"]: item["currentValue"]
        for item in config_updates[-1]["configOptions"]
    }["thinking_mode"] == "on"


@pytest.mark.asyncio
async def test_model_command_switches_model_and_emits_updates(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    def _resolve_model(self: DemoACPServer, model_id: str) -> MessageModel:
        assert model_id == "custom:alt-model"
        return MessageModel(provider_id="custom", model_id="alt-model")

    monkeypatch.setattr(DemoACPServer, "_resolve_message_model", _resolve_model)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))
    client.updates.clear()

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("/model custom:alt-model")],
    )

    agent_text = "".join(
        update.content.text
        for _, update in client.updates
        if isinstance(update, AgentMessageChunk) and isinstance(update.content, TextContentBlock)
    )
    config_updates = [
        update.model_dump(mode="json", by_alias=True)
        for _, update in client.updates
        if isinstance(update, ConfigOptionUpdate)
    ]

    assert prompt_response.stop_reason == "end_turn"
    assert "Switched to model `custom:alt-model`." in agent_text
    assert {
        item["id"]: item["currentValue"]
        for item in config_updates[-1]["configOptions"]
    }["model"] == "custom:alt-model"


@pytest.mark.asyncio
async def test_compact_command_runs_runtime_with_compaction_part(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    seen_agents: list[str | None] = []
    seen_parts: list[list[Any]] = []

    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        seen_agents.append(prompt_input.agent)
        seen_parts.append(list(prompt_input.parts))
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        assistant.agent = prompt_input.agent or "build"
        assistant.finish = "stop"
        assistant.time.completed = 1
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))
    await server.set_session_mode(session_id=session_response.session_id, mode_id="plan")

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("/compact focus on action items")],
    )

    assert prompt_response.stop_reason == "end_turn"
    assert seen_agents == ["plan"]
    assert len(seen_parts) == 1
    assert len(seen_parts[0]) == 1
    assert isinstance(seen_parts[0][0], CompactionPart)
    assert seen_parts[0][0].prompt == "focus on action items"


@pytest.mark.asyncio
async def test_init_command_forces_build_agent(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    seen_agents: list[str | None] = []
    seen_texts: list[str] = []

    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        seen_agents.append(prompt_input.agent)
        seen_texts.extend(
            part.text
            for part in prompt_input.parts
            if isinstance(part, TextPart)
        )
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        assistant.agent = prompt_input.agent or "build"
        assistant.finish = "stop"
        assistant.time.completed = 1
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))
    await server.set_session_mode(session_id=session_response.session_id, mode_id="plan")

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("/init add pytest setup")],
    )

    assert prompt_response.stop_reason == "end_turn"
    assert seen_agents == ["build"]
    assert any("Additional context from the user:\nadd pytest setup" in text for text in seen_texts)


@pytest.mark.asyncio
async def test_todos_command_emits_session_todos_without_runtime_prompt(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    async def _unexpected_prompt(_prompt_input: PromptInput) -> MessageWithParts:
        raise AssertionError("runtime prompt should not be called for /todos")

    monkeypatch.setattr(SessionPrompt, "prompt", _unexpected_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    await TodoSession.update(TodoUpdateInput(
        session_id=session_response.session_id,
        todos=[
            TodoInfo(
                id="1",
                content="Wire ACP todo command",
                status="in_progress",
                priority="high",
            )
        ],
    ))

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("/todos")],
    )

    agent_text = "".join(
        update.content.text
        for _, update in client.updates
        if isinstance(update, AgentMessageChunk) and isinstance(update.content, TextContentBlock)
    )

    assert prompt_response.stop_reason == "end_turn"
    assert "Todo list:" in agent_text
    assert "Wire ACP todo command" in agent_text


@pytest.mark.asyncio
@pytest.mark.asyncio
async def test_acp_source_respects_unified_tool_access_rules(
    tmp_path,
    runtime_stubs,
) -> None:
    tool_names = [
        tool.name
        for tool in ToolResolver.filter_tools_for_mode(
            [
                SimpleNamespace(
                    name=Constants.ToolNames.TODO_WRITE,
                    tool_access=ToolAccess(sources=(ToolAccessSource.ACP,)),
                ),
                SimpleNamespace(name=Constants.ToolNames.TODO_READ),
                SimpleNamespace(
                    name=Constants.ToolNames.TASK_CREATE,
                    tool_access=ToolAccess(sources=(ToolAccessSource.TUI,)),
                ),
                SimpleNamespace(
                    name=Constants.ToolNames.TASK_LIST,
                    tool_access=ToolAccess(sources=(ToolAccessSource.TUI,)),
                ),
                SimpleNamespace(
                    name=Constants.ToolNames.ASK_USER_QUESTION,
                    tool_access=ToolAccess(sources=(ToolAccessSource.TUI,)),
                ),
                SimpleNamespace(name=Constants.ToolNames.TOOL_SEARCH),
            ],
            mode=AgentMode.TUI,
            source=ChannelSource.ACP,
        )
    ]

    assert Constants.ToolNames.TODO_WRITE in tool_names
    assert Constants.ToolNames.TODO_READ in tool_names
    assert Constants.ToolNames.TOOL_SEARCH in tool_names
    assert Constants.ToolNames.TASK_CREATE not in tool_names
    assert Constants.ToolNames.TASK_LIST not in tool_names
    assert Constants.ToolNames.ASK_USER_QUESTION not in tool_names


@pytest.mark.asyncio
async def test_prompt_uses_acp_source(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    seen_sources: list[ChannelSource | None] = []

    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        seen_sources.append(prompt_input.source)
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        assistant.finish = "stop"
        assistant.time.completed = 1
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("hello")],
    )

    assert prompt_response.stop_reason == "end_turn"
    assert seen_sources == [ChannelSource.ACP]


@pytest.mark.asyncio
async def test_prompt_does_not_echo_live_user_message_back_to_client(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        assistant.finish = "stop"
        assistant.time.completed = 1
        await Bus.publish(BusEvents.MessageUpdated, MessageUpdatedPayload(info=assistant))
        await Bus.publish(BusEvents.MessagePartDelta, MessagePartDeltaPayload(
            session_id=prompt_input.session_id,
            message_id=assistant.id,
            part_id="part-text",
            field="text",
            delta="Hello from runtime",
        ))
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("hello")],
    )

    assert prompt_response.stop_reason == "end_turn"
    assert not any(isinstance(update, UserMessageChunk) for _, update in client.updates)
    agent_text = "".join(
        update.content.text
        for _, update in client.updates
        if isinstance(update, AgentMessageChunk) and isinstance(update.content, TextContentBlock)
    )
    assert "Hello from runtime" in agent_text


def test_tool_kind_maps_common_stateful_tools() -> None:
    assert tool_kind(Constants.ToolNames.TASK_CREATE) == "edit"
    assert tool_kind(Constants.ToolNames.TASK_LIST) == "read"
    assert tool_kind(Constants.ToolNames.AGENT) == "execute"
    assert tool_kind(Constants.ToolNames.CRON_LIST) == "read"
    assert tool_kind(Constants.ToolNames.ENTER_WORKTREE) == "switch_mode"
    assert tool_kind(Constants.ToolNames.TODO_WRITE) == "think"
    assert tool_kind(Constants.ToolNames.WEB_SEARCH) == "fetch"


def test_tool_call_snapshot_formats_search_and_fetch_titles() -> None:
    glob_snapshot = tool_call_snapshot(ToolPart(
        id="glob-1",
        message_id="message-1",
        session_id="session-1",
        call_id="call-glob-1",
        tool="Glob",
        state=ToolStatePending(
            input={"path": "src", "pattern": "*.py"},
            raw="",
        ),
    ))
    assert glob_snapshot is not None
    assert glob_snapshot["title"] == "Find `src` `*.py`"

    grep_snapshot = tool_call_snapshot(ToolPart(
        id="grep-1",
        message_id="message-1",
        session_id="session-1",
        call_id="call-grep-1",
        tool="Grep",
        state=ToolStatePending(
            input={"pattern": "Agent", "path": "we0_agent", "include": "*.py"},
            raw="",
        ),
    ))
    assert grep_snapshot is not None
    assert grep_snapshot["title"] == 'grep --include="*.py" "Agent" we0_agent'

    web_search_snapshot = tool_call_snapshot(ToolPart(
        id="web-search-1",
        message_id="message-1",
        session_id="session-1",
        call_id="call-web-search-1",
        tool="WebSearch",
        state=ToolStatePending(
            input={
                "query": "acp protocol",
                "allowed_domains": ["agentclientprotocol.com"],
                "blocked_domains": ["example.com"],
            },
            raw="",
        ),
    ))
    assert web_search_snapshot is not None
    assert web_search_snapshot["title"] == (
        '"acp protocol" (allowed: agentclientprotocol.com) (blocked: example.com)'
    )

    web_fetch_snapshot = tool_call_snapshot(ToolPart(
        id="web-fetch-1",
        message_id="message-1",
        session_id="session-1",
        call_id="call-web-fetch-1",
        tool="WebFetch",
        state=ToolStatePending(
            input={"url": "https://agentclientprotocol.com"},
            raw="",
        ),
    ))
    assert web_fetch_snapshot is not None
    assert web_fetch_snapshot["title"] == "Fetch https://agentclientprotocol.com"

    enter_plan_snapshot = tool_call_snapshot(ToolPart(
        id="enter-plan-1",
        message_id="message-1",
        session_id="session-1",
        call_id="call-enter-plan-1",
        tool=Constants.ToolNames.ENTER_PLAN_MODE,
        state=ToolStateRunning(
            input={},
            title="Switching to plan agent",
            time=TimeStartOnly(start=1),
        ),
    ))
    assert enter_plan_snapshot is not None
    assert enter_plan_snapshot["title"] == "EnterPlanMode"

    exit_plan_snapshot = tool_call_snapshot(ToolPart(
        id="exit-plan-1",
        message_id="message-1",
        session_id="session-1",
        call_id="call-exit-plan-1",
        tool=Constants.ToolNames.EXIT_PLAN_MODE,
        state=ToolStatePending(
            input={},
            raw="",
        ),
    ))
    assert exit_plan_snapshot is not None
    assert exit_plan_snapshot["title"] == "Ready to code?"


def test_tool_call_snapshot_suppresses_glob_and_grep_completed_outputs() -> None:
    glob_snapshot = tool_call_snapshot(ToolPart(
        id="glob-completed-1",
        message_id="message-1",
        session_id="session-1",
        call_id="call-glob-completed-1",
        tool="Glob",
        state=ToolStateCompleted(
            input={"pattern": "*.py"},
            output="/tmp/a.py\n/tmp/b.py",
            title="Glob",
            time=TimeRangeCompacted(start=1, end=2),
        ),
    ))
    assert glob_snapshot is not None
    assert glob_snapshot["title"] == "Find `*.py`"
    assert glob_snapshot["content"] is None
    assert glob_snapshot["raw_output"] is None

    grep_snapshot = tool_call_snapshot(ToolPart(
        id="grep-completed-1",
        message_id="message-1",
        session_id="session-1",
        call_id="call-grep-completed-1",
        tool="Grep",
        state=ToolStateCompleted(
            input={"pattern": "Agent"},
            output="Found 2 matches",
            title="Grep",
            time=TimeRangeCompacted(start=1, end=2),
        ),
    ))
    assert grep_snapshot is not None
    assert grep_snapshot["title"] == 'grep "Agent"'
    assert grep_snapshot["content"] is None
    assert grep_snapshot["raw_output"] is None


def test_tool_locations_adds_line_for_read_requests() -> None:
    assert [item.model_dump(mode="json", by_alias=True, exclude_none=True) for item in tool_locations({"filepath": "/tmp/readme.md"}) or []] == [
        {"path": "/tmp/readme.md", "line": 1}
    ]
    assert [item.model_dump(mode="json", by_alias=True, exclude_none=True) for item in tool_locations({"filepath": "/tmp/readme.md", "offset": 50}) or []] == [
        {"path": "/tmp/readme.md", "line": 50}
    ]


def test_tool_locations_uses_diff_hunks_for_edit_metadata() -> None:
    assert [item.model_dump(mode="json", by_alias=True, exclude_none=True) for item in tool_locations(
        {"filepath": "/tmp/demo.py"},
        metadata={
            "filepath": "/tmp/demo.py",
            "diff": (
                "--- /tmp/demo.py\n"
                "+++ /tmp/demo.py\n"
                "@@ -3,1 +5,1 @@\n"
                "-foo\n"
                "+bar\n"
                "@@ -12,1 +15,1 @@\n"
                "-baz\n"
                "+qux\n"
            ),
        },
    ) or []] == [
        {"path": "/tmp/demo.py", "line": 5},
        {"path": "/tmp/demo.py", "line": 15},
    ]


def test_tool_call_snapshot_includes_precise_locations() -> None:
    read_snapshot = tool_call_snapshot(ToolPart(
        id="read-1",
        message_id="message-1",
        session_id="session-1",
        call_id="call-read-1",
        tool="Read",
        state=ToolStatePending(
            input={"filepath": "readme.md", "offset": 50},
            raw="",
        ),
    ))
    assert read_snapshot is not None
    assert [item.model_dump(mode="json", by_alias=True, exclude_none=True) for item in read_snapshot["locations"] or []] == [
        {"path": "readme.md", "line": 50}
    ]

    edit_snapshot = tool_call_snapshot(ToolPart(
        id="edit-1",
        message_id="message-1",
        session_id="session-1",
        call_id="call-edit-1",
        tool="Edit",
        state=ToolStateCompleted(
            input={"filepath": "demo.py", "old_string": "foo", "new_string": "bar"},
            output="Edit applied successfully.",
            title="Edit demo.py",
            metadata={
                "filepath": "demo.py",
                "diff": (
                    "--- demo.py\n"
                    "+++ demo.py\n"
                    "@@ -3,1 +5,1 @@\n"
                    "-foo\n"
                    "+bar\n"
                ),
                "old_text": "foo\n",
                "new_text": "bar\n",
            },
            time=TimeRangeCompacted(start=1, end=2),
        ),
    ))
    assert edit_snapshot is not None
    assert [item.model_dump(mode="json", by_alias=True, exclude_none=True) for item in edit_snapshot["locations"] or []] == [
        {"path": "demo.py", "line": 5}
    ]


def test_extract_lsp_locations_collects_nested_definition_targets() -> None:
    result = extract_lsp_locations([
        {
            "uri": "file:///tmp/src/app.py",
            "range": {
                "start": {"line": 12, "character": 4},
                "end": {"line": 12, "character": 12},
            },
        },
        {
            "targetUri": "file:///tmp/src/lib.py",
            "targetSelectionRange": {
                "start": {"line": 30, "character": 2},
                "end": {"line": 30, "character": 8},
            },
        },
    ])

    assert result == [
        {"path": "/tmp/src/app.py", "line": 12},
        {"path": "/tmp/src/lib.py", "line": 30},
    ]


def test_tool_locations_prefers_lsp_metadata_locations() -> None:
    assert [item.model_dump(mode="json", by_alias=True, exclude_none=True) for item in tool_locations(
        {"filepath": "/tmp/original.py", "line": 9, "character": 3},
        metadata={
            "detail_kind": "lsp",
            "filepath": "/tmp/original.py",
            "locations": [
                {"path": "/tmp/definition.py", "line": 42},
                {"path": "/tmp/reference.py", "line": 7},
            ],
        },
    ) or []] == [
        {"path": "/tmp/definition.py", "line": 42},
        {"path": "/tmp/reference.py", "line": 7},
    ]


def test_tool_content_items_prefers_native_diff_and_renders_todos_metadata() -> None:
    items = tool_content_items(
        '[{"id":"1","content":"noop"}]',
        tool_name="Edit",
        metadata={
            "filepath": "/tmp/demo.py",
            "diff": "--- a/demo.py\n+++ b/demo.py\n@@\n-old\n+new",
            "old_text": "old\n",
            "new_text": "new\n",
            "todos": [
                {
                    "id": "1",
                    "status": "in_progress",
                    "priority": "high",
                    "content": "Ship ACP todo UI",
                }
            ],
        },
    )

    payloads = [item.model_dump(mode="json", by_alias=True) for item in items or []]

    assert any(
        payload["type"] == "diff"
        and payload["path"] == "/tmp/demo.py"
        and payload["oldText"] == "old\n"
        and payload["newText"] == "new\n"
        for payload in payloads
    )
    assert any(
        payload.get("type") == "content"
        and payload["content"]["type"] == "text"
        and "Todo list:\n- #1 [in_progress] [high] Ship ACP todo UI" in payload["content"]["text"]
        for payload in payloads
    )
    assert not any(
        payload.get("type") == "content"
        and payload["content"]["type"] == "text"
        and payload["content"]["text"].startswith("```diff\n--- a/demo.py")
        for payload in payloads
    )
    assert not any(
        payload.get("type") == "content"
        and payload["content"]["type"] == "text"
        and payload["content"]["text"] == '[{"id":"1","content":"noop"}]'
        for payload in payloads
    )


def test_tool_content_items_falls_back_to_text_diff_without_native_context() -> None:
    items = tool_content_items(
        None,
        metadata={"diff": "--- a/demo.py\n+++ b/demo.py\n@@\n-old\n+new"},
    )

    payloads = [item.model_dump(mode="json", by_alias=True) for item in items or []]

    assert any(
        payload["type"] == "content"
        and payload["content"]["type"] == "text"
        and payload["content"]["text"].startswith("```diff\n--- a/demo.py")
        for payload in payloads
    )


def test_tool_content_items_renders_terminal_ref_for_acp_shell_metadata() -> None:
    items = tool_content_items(
        "terminal ok",
        metadata={
            "detail_kind": "shell",
            "transport": "acp-terminal",
            "terminal_id": "terminal-1",
        },
    )

    payloads = [item.model_dump(mode="json", by_alias=True) for item in items or []]

    assert payloads == [
        {
            "_meta": None,
            "terminalId": "terminal-1",
            "type": "terminal",
        }
    ]


def test_tool_content_items_renders_tool_search_references() -> None:
    items = tool_content_items(
        None,
        metadata={"tool_references": ["Bash"]},
    )

    payloads = [item.model_dump(mode="json", by_alias=True) for item in items or []]

    assert payloads == [
        {
            "_meta": None,
            "content": {
                "_meta": None,
                "annotations": None,
                "text": "Tool: Bash",
                "type": "text",
            },
            "type": "content",
        }
    ]


@pytest.mark.asyncio
async def test_tool_search_uses_acp_title(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def _fake_ask(*_args: Any, **_kwargs: Any) -> None:
        return None

    async def _capture_metadata(*, title: str | None = None, metadata: Any = None) -> None:
        captured["title"] = title
        captured["metadata"] = metadata

    monkeypatch.setattr("we0_agent.core.permission.permission.PermissionNext.ask", _fake_ask)
    monkeypatch.setattr(
        "we0_agent.core.mcp.builtins.tool_search.get_deferred_tools",
        lambda _ctx=None: asyncio.sleep(0, result={"Bash": "Execute shell commands"}),
    )

    ctx = ToolContext(
        session_id="session-1",
        message_id="message-1",
        call_id="call-1",
        abort=asyncio.Event(),
        agent="build",
        mode=AgentMode.TUI,
        source=ChannelSource.ACP,
        metadata_cb=_capture_metadata,
    )

    result = await tool_search("select:Bash", ctx)

    assert captured["title"] == "ToolSearch"
    assert result.structured_content == {"tool_references": ["Bash"]}


@pytest.mark.asyncio
async def test_reasoning_visibility_hide_suppresses_thought_updates(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        await Bus.publish(BusEvents.MessageUpdated, MessageUpdatedPayload(info=assistant))
        await Bus.publish(BusEvents.MessagePartUpdated, MessagePartUpdatedPayload(part=ReasoningPart(
            id="reasoning-1",
            message_id=assistant.id,
            session_id=prompt_input.session_id,
            text="hidden chain of thought",
            time=TimeStart(start=1, end=1),
        )))
        assistant.finish = "stop"
        assistant.time.completed = 1
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    await server.set_config_option(
        config_id="reasoning_visibility",
        session_id=session_response.session_id,
        value="hide",
    )
    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("think quietly")],
    )

    assert prompt_response.stop_reason == "end_turn"
    assert not any(isinstance(update, AgentThoughtChunk) for _, update in client.updates)


@pytest.mark.asyncio
async def test_permission_mode_allow_once_skips_client_permission_prompt(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        await Bus.publish(BusEvents.MessageUpdated, MessageUpdatedPayload(info=assistant))
        note = await PermissionNext.ask(
            prompt_input.session_id,
            Constants.PermissionNames.WRITE,
            ["notes.txt"],
            message="Need permission to write notes.txt",
            always=["notes.txt"],
            tool=PermissionToolRef(message_id=assistant.id, call_id="tool-1"),
        )
        await Bus.publish(BusEvents.MessagePartUpdated, MessagePartUpdatedPayload(part=TextPart(
            id="assistant-text",
            message_id=assistant.id,
            session_id=prompt_input.session_id,
            text=f"permission={note!r}",
            time=TimeStart(start=2, end=2),
        )))
        assistant.finish = "stop"
        assistant.time.completed = 2
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    await server.set_config_option(
        config_id="permission_mode",
        session_id=session_response.session_id,
        value="allow_once",
    )
    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("write this")],
    )

    assert prompt_response.stop_reason == "end_turn"
    assert client.permission_requests == []


@pytest.mark.asyncio
async def test_enter_plan_mode_completion_updates_current_mode(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        assistant.agent = "plan"
        await Bus.publish(BusEvents.MessageUpdated, MessageUpdatedPayload(info=assistant))
        completed = ToolPart(
            id="tool-part",
            message_id=assistant.id,
            session_id=prompt_input.session_id,
            call_id="enter-plan-1",
            tool=Constants.ToolNames.ENTER_PLAN_MODE,
            state=ToolStateCompleted(
                input={},
                output="Entered plan mode.",
                title="Switching to plan agent",
                metadata={},
                time=TimeRangeCompacted(start=1, end=2),
            ),
        )
        await Bus.publish(BusEvents.MessagePartUpdated, MessagePartUpdatedPayload(part=completed))
        assistant.finish = "stop"
        assistant.time.completed = 2
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))
    client.updates.clear()

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("plan this carefully")],
    )

    mode_updates = [
        update for _, update in client.updates if isinstance(update, CurrentModeUpdate)
    ]

    assert prompt_response.stop_reason == "end_turn"
    assert mode_updates
    assert mode_updates[-1].current_mode_id == "plan"


@pytest.mark.asyncio
async def test_exit_plan_mode_permission_uses_claude_style_options_and_updates_mode(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        await Bus.publish(BusEvents.MessageUpdated, MessageUpdatedPayload(info=assistant))
        await PermissionNext.ask(
            prompt_input.session_id,
            Constants.PermissionNames.PLAN_EXIT,
            [Constants.PermissionNames.ALL],
            message="Ready to code?",
            always=[Constants.PermissionNames.ALL],
            tool=PermissionToolRef(message_id=assistant.id, call_id="exit-plan-1"),
        )
        assistant.finish = "stop"
        assistant.time.completed = 2
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    client = RecordingClient()
    client.permission_response = RequestPermissionResponse(
        outcome=AllowedOutcome(option_id="acceptEdits", outcome="selected"),
    )
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))
    await server.set_session_mode(
        session_id=session_response.session_id,
        mode_id="plan",
    )
    client.updates.clear()

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("review the plan")],
    )

    assert prompt_response.stop_reason == "end_turn"
    assert len(client.permission_requests) == 1
    assert [option.name for option in client.permission_requests[0]["options"]] == [
        "Yes, and bypass permissions",
        "Yes, and auto-accept edits",
        "Yes, and manually approve edits",
        "No, keep planning",
    ]

    permission_tool_call = client.permission_requests[0]["tool_call"].model_dump(mode="json", by_alias=True)
    assert permission_tool_call["title"] == "Ready to code?"
    assert permission_tool_call["kind"] == "switch_mode"

    mode_updates = [
        update for _, update in client.updates if isinstance(update, CurrentModeUpdate)
    ]
    config_updates = [
        update.model_dump(mode="json", by_alias=True)
        for _, update in client.updates
        if isinstance(update, ConfigOptionUpdate)
    ]

    assert mode_updates
    assert mode_updates[-1].current_mode_id == "build"
    assert config_updates
    assert {
        item["id"]: item["currentValue"]
        for item in config_updates[-1]["configOptions"]
    }["permission_mode"] == "allow_once"


@pytest.mark.asyncio
async def test_bind_session_mcp_servers_registers_session_overlay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    child = FastMCP(name="demo")

    @child.tool(name="ping")
    def _ping() -> str:
        return "pong"

    monkeypatch.setattr(
        "we0_agent.core.mcp.mcp_manager.get_mcp_config_loader",
        lambda: EnhancedMCPConfig(mcpServers={}),
    )
    monkeypatch.setattr("we0_agent.acp.mcp_adapter.create_proxy", lambda *_args, **_kwargs: child)

    await bind_session_mcp_servers(
        "session-acp",
        [McpServerStdio(name="Demo Server", command="uvx", args=["foo"], env=[])],
    )

    session_tools = await MCPServerManager.get_tools(session_id="session-acp")
    global_tools = await MCPServerManager.get_tools()

    assert [tool.name for tool in session_tools] == ["mcp__demo_server__ping"]
    assert [tool.name for tool in global_tools] == []


@pytest.mark.asyncio
async def test_official_client_mcp_servers_are_visible_to_tool_resolver(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    child = FastMCP(name="demo")

    @child.tool(name="ping")
    def _ping() -> str:
        """Ping demo tool."""
        return "pong"

    async def _fake_build_description(*, caller_agent: str) -> str:
        assert caller_agent == "build"
        return "agent"

    class _Processor:
        def part_from_tool_call(self, _call_id: str) -> None:
            return None

    monkeypatch.setattr(
        "we0_agent.core.mcp.mcp_manager.get_mcp_config_loader",
        lambda: EnhancedMCPConfig(mcpServers={}),
    )
    monkeypatch.setattr("we0_agent.acp.mcp_adapter.create_proxy", lambda *_args, **_kwargs: child)
    monkeypatch.setattr("we0_agent.core.session.tool_resolver.build_description", _fake_build_description)
    monkeypatch.setattr(
        ToolResolver,
        "supports_feature",
        staticmethod(lambda *_args: False),
    )

    client_impl = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)

    async with connected_client(server, client_impl) as client_conn:
        await client_conn.initialize(protocol_version=acp.PROTOCOL_VERSION)
        session_response = await client_conn.new_session(
            cwd=str(tmp_path.resolve()),
            mcp_servers=[McpServerStdio(name="Demo Server", command="uvx", args=["foo"], env=[])],
        )

    resolved = await ToolResolver.resolve(
        session_id=session_response.session_id,
        message_id="message-1",
        abort=asyncio.Event(),
        agent_name="build",
        messages=[],
        processor=_Processor(),
        provider_id="test",
        model_id="demo",
        mode=AgentMode.TUI,
        source=ChannelSource.ACP,
    )

    assert resolved.litellm_tools is not None
    assert [tool["function"]["name"] for tool in resolved.litellm_tools] == ["mcp__demo_server__ping"]


@pytest.mark.asyncio
async def test_acp_client_fs_tools_shadow_builtins_and_use_client_bridge(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    global_mcp = FastMCP(name="global-fs")

    @global_mcp.tool(name="Read")
    def _global_read() -> str:
        raise AssertionError("shadowed global Read should not run")

    @global_mcp.tool(name="Write")
    def _global_write() -> str:
        raise AssertionError("shadowed global Write should not run")

    @global_mcp.tool(name="Edit")
    def _global_edit() -> str:
        raise AssertionError("shadowed global Edit should not run")

    monkeypatch.setattr(
        "we0_agent.core.mcp.mcp_manager.get_mcp_config_loader",
        lambda: EnhancedMCPConfig(mcpServers={
            "builtin": BuiltinMCPServer(module="demo.global.fs:mcp"),
        }),
    )
    async def _fake_build_description(**_kwargs: Any) -> str:
        return "agent"

    monkeypatch.setattr("we0_agent.core.session.tool_resolver.build_description", _fake_build_description)
    monkeypatch.setattr(ToolResolver, "supports_feature", staticmethod(lambda *_args: False))
    MCPServerManager._builtin_cache["demo.global.fs:mcp"] = global_mcp

    client = RecordingClient()
    client.read_text_file_response = ReadTextFileResponse(content="alpha\nbeta")

    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    await server.initialize(
        protocol_version=acp.PROTOCOL_VERSION,
        client_capabilities={"fs": {"readTextFile": True, "writeTextFile": True}},
    )

    session_response = await server.new_session(cwd=str(tmp_path.resolve()))
    overlay = MCPServerManager.get_session_overlay(session_response.session_id)

    assert overlay is not None
    assert overlay.shadowed_tool_names == {"Read", "Write", "Edit"}
    assert overlay.lazy_tool_names == set()

    tool_names, read_result = await _resolve_and_execute_tool(
        server=server,
        cwd=str(tmp_path.resolve()),
        session_id=session_response.session_id,
        tool_name="Read",
        tool_input={"filepath": "notes.txt", "offset": 1, "limit": 2},
    )

    assert tool_names == ["Read", "Write", "Edit"]
    assert client.read_text_file_calls == [{
        "path": str((tmp_path / "notes.txt").resolve()),
        "session_id": session_response.session_id,
        "limit": 2,
        "line": 2,
    }]
    assert "2| alpha" in read_result.output
    assert "3| beta" in read_result.output

    _, write_result = await _resolve_and_execute_tool(
        server=server,
        cwd=str(tmp_path.resolve()),
        session_id=session_response.session_id,
        tool_name="Write",
        tool_input={"filepath": "notes.txt", "content": "updated"},
    )

    assert client.write_text_file_calls == [{
        "content": "updated",
        "path": str((tmp_path / "notes.txt").resolve()),
        "session_id": session_response.session_id,
    }]
    assert write_result.output == "Wrote file successfully."
    assert write_result.metadata["filepath"] == str((tmp_path / "notes.txt").resolve())
    assert write_result.metadata["new_text"] == "updated"

    client.read_text_file_calls.clear()
    client.write_text_file_calls.clear()
    client.read_text_file_response = ReadTextFileResponse(content="alpha\nbeta\n")

    _, edit_result = await _resolve_and_execute_tool(
        server=server,
        cwd=str(tmp_path.resolve()),
        session_id=session_response.session_id,
        tool_name="Edit",
        tool_input={
            "filepath": "notes.txt",
            "old_string": "beta",
            "new_string": "gamma",
            "replace_all": False,
        },
    )

    assert client.read_text_file_calls == [{
        "path": str((tmp_path / "notes.txt").resolve()),
        "session_id": session_response.session_id,
        "limit": None,
        "line": None,
    }]
    assert client.write_text_file_calls == [{
        "content": "alpha\ngamma\n",
        "path": str((tmp_path / "notes.txt").resolve()),
        "session_id": session_response.session_id,
    }]
    assert edit_result.output == "Edit applied successfully."
    assert edit_result.metadata["diff"].startswith("--- ")


@pytest.mark.asyncio
async def test_acp_client_terminal_tool_shadows_builtin_and_uses_terminal_bridge(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    global_mcp = FastMCP(name="global-terminal")

    @global_mcp.tool(name="Bash")
    def _global_bash() -> str:
        raise AssertionError("shadowed global Bash should not run")

    monkeypatch.setattr(
        "we0_agent.core.mcp.mcp_manager.get_mcp_config_loader",
        lambda: EnhancedMCPConfig(mcpServers={
            "builtin": BuiltinMCPServer(module="demo.global.terminal:mcp"),
        }),
    )
    async def _fake_build_description(**_kwargs: Any) -> str:
        return "agent"

    monkeypatch.setattr("we0_agent.core.session.tool_resolver.build_description", _fake_build_description)
    monkeypatch.setattr(ToolResolver, "supports_feature", staticmethod(lambda *_args: False))
    MCPServerManager._builtin_cache["demo.global.terminal:mcp"] = global_mcp

    client = RecordingClient()
    client.terminal_output_response = TerminalOutputResponse(output="terminal ok", truncated=False)
    client.wait_for_terminal_exit_response = WaitForTerminalExitResponse(exit_code=0)

    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    await server.initialize(
        protocol_version=acp.PROTOCOL_VERSION,
        client_capabilities={"terminal": True},
    )

    session_response = await server.new_session(cwd=str(tmp_path.resolve()))
    overlay = MCPServerManager.get_session_overlay(session_response.session_id)

    assert overlay is not None
    assert overlay.shadowed_tool_names == {"Bash"}
    assert overlay.lazy_tool_names == set()

    tool_names, bash_result = await _resolve_and_execute_tool(
        server=server,
        cwd=str(tmp_path.resolve()),
        session_id=session_response.session_id,
        tool_name="Bash",
        tool_input={
            "command": "pwd",
            "description": "print working directory",
        },
    )

    assert tool_names == ["Bash"]
    assert client.create_terminal_calls == [{
        "command": "/bin/zsh",
        "session_id": session_response.session_id,
        "args": ["-lc", "pwd"],
        "cwd": str(tmp_path.resolve()),
        "env": [],
        "output_byte_limit": 50 * 1024,
    }]
    assert client.wait_for_terminal_exit_calls == [{
        "session_id": session_response.session_id,
        "terminal_id": "terminal-test",
    }]
    assert client.terminal_output_calls == [{
        "session_id": session_response.session_id,
        "terminal_id": "terminal-test",
    }]
    assert client.release_terminal_calls == [{
        "session_id": session_response.session_id,
        "terminal_id": "terminal-test",
    }]
    assert client.kill_terminal_calls == []
    assert bash_result.output == "terminal ok"
    assert bash_result.metadata["terminal_id"] == "terminal-test"
    assert bash_result.metadata["terminal_output_data"] == "terminal ok"


@pytest.mark.asyncio
async def test_acp_client_terminal_tool_falls_back_to_builtin_for_background_execution(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    global_mcp = FastMCP(name="global-terminal")

    @global_mcp.tool(name="Bash")
    def _global_bash() -> str:
        raise AssertionError("shadowed global Bash should not run")

    monkeypatch.setattr(
        "we0_agent.core.mcp.mcp_manager.get_mcp_config_loader",
        lambda: EnhancedMCPConfig(mcpServers={
            "builtin": BuiltinMCPServer(module="demo.global.terminal:mcp"),
        }),
    )

    async def _fake_build_description(**_kwargs: Any) -> str:
        return "agent"

    fallback_calls: list[dict[str, Any]] = []

    async def _fake_builtin_bash(
        *,
        command: str,
        description: str,
        ctx: ToolContext,
        timeout: int | None = None,
        cwd: str | None = None,
        run_in_background: bool | None = None,
    ) -> ToolResult:
        fallback_calls.append({
            "command": command,
            "description": description,
            "session_id": ctx.tool_session_id,
            "timeout": timeout,
            "cwd": cwd,
            "run_in_background": run_in_background,
        })
        return ToolResult(content=[TextContent(type="text", text="background ok")])

    monkeypatch.setattr("we0_agent.core.session.tool_resolver.build_description", _fake_build_description)
    monkeypatch.setattr(ToolResolver, "supports_feature", staticmethod(lambda *_args: False))
    monkeypatch.setattr("we0_agent.core.mcp.builtins.bash.bash", _fake_builtin_bash)
    MCPServerManager._builtin_cache["demo.global.terminal:mcp"] = global_mcp

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    await server.initialize(
        protocol_version=acp.PROTOCOL_VERSION,
        client_capabilities={"terminal": True},
    )

    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    tool_names, bash_result = await _resolve_and_execute_tool(
        server=server,
        cwd=str(tmp_path.resolve()),
        session_id=session_response.session_id,
        tool_name="Bash",
        tool_input={
            "command": "sleep 1",
            "description": "run later",
            "run_in_background": True,
        },
    )

    assert tool_names == ["Bash"]
    assert fallback_calls == [{
        "command": "sleep 1",
        "description": "run later",
        "session_id": session_response.session_id,
        "timeout": 120,
        "cwd": None,
        "run_in_background": True,
    }]
    assert client.create_terminal_calls == []
    assert client.wait_for_terminal_exit_calls == []
    assert client.terminal_output_calls == []
    assert client.release_terminal_calls == []
    assert bash_result.output == "background ok"


@pytest.mark.asyncio
async def test_prompt_bridges_acp_terminal_metadata_into_tool_updates(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        await Bus.publish(BusEvents.MessageUpdated, MessageUpdatedPayload(info=assistant))

        running = ToolPart(
            id="tool-part-terminal",
            message_id=assistant.id,
            session_id=prompt_input.session_id,
            call_id="tool-terminal-1",
            tool="Bash",
            state=ToolStateRunning(
                input={"command": "pwd", "description": "print working directory"},
                title="pwd",
                metadata={
                    "detail_kind": "shell",
                    "transport": "acp-terminal",
                    "terminal_id": "terminal-xyz",
                },
                time=TimeStartOnly(start=1),
            ),
        )
        await Bus.publish(BusEvents.MessagePartUpdated, MessagePartUpdatedPayload(part=running))

        completed = running.model_copy(update={
            "state": ToolStateCompleted(
                input={"command": "pwd", "description": "print working directory"},
                output="terminal ok",
                title="pwd",
                metadata={
                    "detail_kind": "shell",
                    "transport": "acp-terminal",
                    "terminal_id": "terminal-xyz",
                    "terminal_output_data": "terminal ok",
                    "exit_code": 0,
                    "signal": None,
                },
                time=TimeRangeCompacted(start=1, end=2),
            )
        })
        await Bus.publish(BusEvents.MessagePartUpdated, MessagePartUpdatedPayload(part=completed))

        assistant.finish = "stop"
        assistant.time.completed = 3
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("run pwd")],
    )

    assert prompt_response.stop_reason == "end_turn"

    tool_starts = [
        update.model_dump(mode="json", by_alias=True)
        for _, update in client.updates
        if isinstance(update, ToolCallStart)
    ]
    tool_progress = [
        update.model_dump(mode="json", by_alias=True)
        for _, update in client.updates
        if isinstance(update, ToolCallProgress)
    ]

    assert len(tool_starts) == 1
    assert any(
        item["type"] == "terminal" and item["terminalId"] == "terminal-xyz"
        for item in tool_starts[0]["content"]
    )
    assert tool_starts[0]["_meta"]["terminal_info"] == {"terminal_id": "terminal-xyz"}

    assert any(
        update.get("_meta", {}).get("terminal_output") == {
            "terminal_id": "terminal-xyz",
            "data": "terminal ok",
        }
        for update in tool_progress
    )
    assert any(
        update.get("_meta", {}).get("terminal_exit") == {
            "terminal_id": "terminal-xyz",
            "exit_code": 0,
            "signal": None,
        }
        for update in tool_progress
    )


@pytest.mark.asyncio
async def test_prompt_emits_usage_update(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        assistant.tokens = Tokens(total=321, input=200, output=121)
        assistant.cost = 0.42
        assistant.finish = "stop"
        assistant.time.completed = 1
        await Bus.publish(BusEvents.MessageUpdated, MessageUpdatedPayload(info=assistant))
        return MessageWithParts(info=assistant, parts=[])

    def _usage_context_window(_info: AssistantMessage) -> int:
        return 200_000

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)
    monkeypatch.setattr("we0_agent.acp.bridge.ACPStreamBridge._usage_context_window", staticmethod(_usage_context_window))

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("measure usage")],
    )

    usage_updates = [update for _, update in client.updates if isinstance(update, UsageUpdate)]

    assert prompt_response.stop_reason == "end_turn"
    assert len(usage_updates) == 1
    assert usage_updates[0].used == 321
    assert usage_updates[0].size == 200_000
    assert usage_updates[0].cost is not None
    assert usage_updates[0].cost.amount == pytest.approx(0.42)
    assert usage_updates[0].cost.currency == "USD"


@pytest.mark.asyncio
async def test_prompt_response_includes_official_usage(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        assistant.tokens = Tokens(total=123, input=70, output=30, reasoning=10)
        assistant.tokens.cache.read = 8
        assistant.tokens.cache.write = 5
        assistant.finish = "stop"
        assistant.time.completed = 1
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("measure turn usage")],
    )

    usage = prompt_response.model_dump(mode="json", by_alias=True)["usage"]

    assert prompt_response.stop_reason == "end_turn"
    assert usage == {
        "inputTokens": 70,
        "outputTokens": 30,
        "totalTokens": 123,
        "thoughtTokens": 10,
        "cachedReadTokens": 8,
        "cachedWriteTokens": 5,
    }


@pytest.mark.asyncio
async def test_prompt_maps_length_finish_to_max_tokens(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        assistant.tokens = Tokens(total=256, input=200, output=56)
        assistant.finish = "length"
        assistant.time.completed = 1
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("force truncation")],
    )

    assert prompt_response.stop_reason == "max_tokens"
    assert prompt_response.usage is not None
    assert prompt_response.usage.totalTokens == 256


@pytest.mark.asyncio
async def test_prompt_streams_real_bus_updates(tmp_path, monkeypatch: pytest.MonkeyPatch, runtime_stubs) -> None:
    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        await Bus.publish(BusEvents.SessionUpdated, SessionInfoPayload(info=SessionInfo(
            id=prompt_input.session_id,
            slug="slug",
            project_id="project",
            directory=Instance.directory(),
            title="Chat Title",
            version="1.0.0",
            time=SessionTime(created=1, updated=2),
        )))
        await Bus.publish(BusEvents.MessageUpdated, MessageUpdatedPayload(info=assistant))
        await Bus.publish(BusEvents.MessagePartDelta, MessagePartDeltaPayload(
            session_id=prompt_input.session_id,
            message_id=assistant.id,
            part_id="part-text",
            field="text",
            delta="Hello from runtime",
        ))
        assistant.finish = "stop"
        assistant.time.completed = 2
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("hi there")],
    )

    assert prompt_response.stop_reason == "end_turn"
    assert any(isinstance(update, SessionInfoUpdate) for _, update in client.updates)
    assert not any(isinstance(update, UserMessageChunk) for _, update in client.updates)
    agent_text = "".join(
        update.content.text
        for _, update in client.updates
        if isinstance(update, AgentMessageChunk) and isinstance(update.content, TextContentBlock)
    )
    assert "Hello from runtime" in agent_text


@pytest.mark.asyncio
async def test_prompt_bridges_tool_calls_and_permission_requests(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        await Bus.publish(BusEvents.MessageUpdated, MessageUpdatedPayload(info=assistant))

        running = ToolPart(
            id="tool-part",
            message_id=assistant.id,
            session_id=prompt_input.session_id,
            call_id="tool-1",
            tool="Write",
            state=ToolStateRunning(
                input={"path": "notes.txt", "content": "hello"},
                title="Write notes.txt",
                time=TimeStartOnly(start=1),
            ),
        )
        await Bus.publish(BusEvents.MessagePartUpdated, MessagePartUpdatedPayload(part=running))

        await PermissionNext.ask(
            prompt_input.session_id,
            Constants.PermissionNames.WRITE,
            ["notes.txt"],
            metadata={"filepath": "notes.txt", "old_text": None, "new_text": "hello"},
            message="Need permission to write notes.txt",
            always=["notes.txt"],
            tool=PermissionToolRef(message_id=assistant.id, call_id="tool-1"),
        )

        completed = running.model_copy(update={
            "state": ToolStateCompleted(
                input={"path": "notes.txt", "content": "hello"},
                output="wrote notes.txt",
                title="Write notes.txt",
                metadata={},
                time=TimeRangeCompacted(start=1, end=2),
            )
        })
        await Bus.publish(BusEvents.MessagePartUpdated, MessagePartUpdatedPayload(part=completed))
        await Bus.publish(BusEvents.MessagePartUpdated, MessagePartUpdatedPayload(part=TextPart(
            id="assistant-text",
            message_id=assistant.id,
            session_id=prompt_input.session_id,
            text="write completed",
            time=TimeStart(start=2, end=2),
        )))

        assistant.finish = "stop"
        assistant.time.completed = 3
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("write a note")],
    )

    assert prompt_response.stop_reason == "end_turn"
    assert len(client.permission_requests) == 1
    option_ids = [option.option_id for option in client.permission_requests[0]["options"]]
    assert option_ids == ["once", "always", "reject"]
    assert [option.name for option in client.permission_requests[0]["options"]] == [
        "Allow once",
        "Always allow in this project",
        "Reject",
    ]
    permission_tool_call = client.permission_requests[0]["tool_call"].model_dump(mode="json", by_alias=True)
    assert any(
        item["type"] == "diff"
        and item["path"] == "notes.txt"
        and item["newText"] == "hello"
        for item in permission_tool_call["content"]
    )

    tool_starts = [update for _, update in client.updates if isinstance(update, ToolCallStart)]
    tool_progress = [update for _, update in client.updates if isinstance(update, ToolCallProgress)]
    assert tool_starts
    assert tool_starts[0].tool_call_id == "tool-1"
    assert tool_starts[0].status == "in_progress"
    start_payload = tool_starts[0].model_dump(mode="json", by_alias=True)
    assert any(
        item["type"] == "diff"
        and item["path"] == "notes.txt"
        and item["newText"] == "hello"
        for item in start_payload["content"]
    )
    assert any(update.status == "completed" for update in tool_progress)


@pytest.mark.asyncio
async def test_prompt_task_tools_emit_plan_updates(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        await TodoSession.update(TodoUpdateInput(session_id=prompt_input.session_id, todos=[]))
        await TaskStorageState.delete_list(prompt_input.session_id)
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        await Bus.publish(BusEvents.MessageUpdated, MessageUpdatedPayload(info=assistant))

        running = ToolPart(
            id="tool-part",
            message_id=assistant.id,
            session_id=prompt_input.session_id,
            call_id="task-tool-1",
            tool=Constants.ToolNames.TASK_CREATE,
            state=ToolStateRunning(
                input={"subject": "Implement ACP plan sync"},
                title="Create task",
                time=TimeStartOnly(start=1),
            ),
        )
        await Bus.publish(BusEvents.MessagePartUpdated, MessagePartUpdatedPayload(part=running))

        await TaskSession.create(TaskCreateInput(
            list_id=prompt_input.session_id,
            subject="Implement ACP plan sync",
            description="Emit ACP plan updates from Task storage.",
        ))

        completed = running.model_copy(update={
            "state": ToolStateCompleted(
                input={"subject": "Implement ACP plan sync"},
                output="Created task #1: Implement ACP plan sync",
                title="Create task",
                metadata={},
                time=TimeRangeCompacted(start=1, end=2),
            )
        })
        await Bus.publish(BusEvents.MessagePartUpdated, MessagePartUpdatedPayload(part=completed))

        assistant.finish = "stop"
        assistant.time.completed = 3
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))
    client.updates.clear()

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("track this task")],
    )

    plan_updates = [
        update.model_dump(mode="json", by_alias=True)
        for _, update in client.updates
        if isinstance(update, AgentPlanUpdate)
    ]

    assert prompt_response.stop_reason == "end_turn"
    assert plan_updates
    assert len(plan_updates[-1]["entries"]) == 1
    assert plan_updates[-1]["entries"][0]["content"].endswith("Implement ACP plan sync")
    assert plan_updates[-1]["entries"][0]["priority"] == "medium"
    assert plan_updates[-1]["entries"][0]["status"] == "pending"

    await TaskStorageState.delete_list(session_response.session_id)


@pytest.mark.asyncio
async def test_prompt_todowrite_emits_plan_updates_without_tool_cards(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        await Bus.publish(BusEvents.MessageUpdated, MessageUpdatedPayload(info=assistant))

        running = ToolPart(
            id="todo-tool-part",
            message_id=assistant.id,
            session_id=prompt_input.session_id,
            call_id="todo-tool-1",
            tool=Constants.ToolNames.TODO_WRITE,
            state=ToolStateRunning(
                input={
                    "todos": [
                        {
                            "id": "1",
                            "content": "Inspect ACP todo rendering",
                            "status": "completed",
                            "priority": "high",
                        },
                        {
                            "id": "2",
                            "content": "Switch bridge to plan_update",
                            "status": "in_progress",
                            "priority": "high",
                        },
                        {
                            "id": "3",
                            "content": "Verify JetBrains rendering",
                            "status": "pending",
                            "priority": "medium",
                        },
                    ]
                },
                title="3 todos",
                time=TimeStartOnly(start=1),
            ),
        )
        await Bus.publish(BusEvents.MessagePartUpdated, MessagePartUpdatedPayload(part=running))

        assistant.finish = "stop"
        assistant.time.completed = 2
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))
    client.updates.clear()

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("track work with todos")],
    )

    plan_updates = [
        update.model_dump(mode="json", by_alias=True)
        for _, update in client.updates
        if isinstance(update, AgentPlanUpdate)
    ]
    tool_updates = [
        update
        for _, update in client.updates
        if isinstance(update, ToolCallStart | ToolCallProgress)
    ]

    assert prompt_response.stop_reason == "end_turn"
    assert plan_updates
    assert [entry["status"] for entry in plan_updates[-1]["entries"]] == [
        "completed",
        "in_progress",
        "pending",
    ]
    assert [entry["content"] for entry in plan_updates[-1]["entries"]] == [
        "#1 Inspect ACP todo rendering",
        "#2 Switch bridge to plan_update",
        "#3 Verify JetBrains rendering",
    ]
    assert not tool_updates


@pytest.mark.asyncio
async def test_load_session_replay_skips_todowrite_tool_cards(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    cwd = str(tmp_path.resolve())
    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=cwd)

    await TodoSession.update(TodoUpdateInput(
        session_id=session_response.session_id,
        todos=[
            TodoInfo(
                id="1",
                content="Restore ACP todo plan",
                status="in_progress",
                priority="high",
            )
        ],
    ))

    assistant = _assistant_message(session_response.session_id, cwd)
    assistant.finish = "stop"
    assistant.time.completed = 2
    todo_part = ToolPart(
        id="todo-tool-part",
        message_id=assistant.id,
        session_id=session_response.session_id,
        call_id="todo-tool-1",
        tool=Constants.ToolNames.TODO_WRITE,
        state=ToolStateCompleted(
            input={
                "todos": [
                    {
                        "id": "1",
                        "content": "Restore ACP todo plan",
                        "status": "in_progress",
                        "priority": "high",
                    }
                ]
            },
            output="Todos updated",
            title="1 todo",
            metadata={
                "todos": [
                    {
                        "id": "1",
                        "content": "Restore ACP todo plan",
                        "status": "in_progress",
                        "priority": "high",
                    }
                ]
            },
            time=TimeRangeCompacted(start=1, end=2),
        ),
    )

    async def _fake_stream_runtime_session_messages(_session_id: str) -> list[MessageWithParts]:
        return [MessageWithParts(info=assistant, parts=[todo_part])]

    monkeypatch.setattr(
        "we0_agent.acp.server.runtime.stream_runtime_session_messages",
        _fake_stream_runtime_session_messages,
    )

    client.updates.clear()
    loaded = await server.load_session(
        cwd=cwd,
        session_id=session_response.session_id,
    )
    await _settle_background_updates()

    plan_updates = [
        update.model_dump(mode="json", by_alias=True)
        for _, update in client.updates
        if isinstance(update, AgentPlanUpdate)
    ]
    todo_tool_updates = [
        update
        for _, update in client.updates
        if isinstance(update, ToolCallStart | ToolCallProgress)
        and getattr(update, "tool_call_id", None) == "todo-tool-1"
    ]

    assert loaded is not None
    assert plan_updates
    assert len(plan_updates[-1]["entries"]) == 1
    assert plan_updates[-1]["entries"][0]["content"] == "#1 Restore ACP todo plan"
    assert plan_updates[-1]["entries"][0]["priority"] == "high"
    assert plan_updates[-1]["entries"][0]["status"] == "in_progress"
    assert not todo_tool_updates


@pytest.mark.asyncio
async def test_prompt_bridges_structured_tool_content(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    live_output = (tmp_path / "live.log").resolve()
    full_output = (tmp_path / "full.log").resolve()

    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        await Bus.publish(BusEvents.MessageUpdated, MessageUpdatedPayload(info=assistant))

        running = ToolPart(
            id="tool-part",
            message_id=assistant.id,
            session_id=prompt_input.session_id,
            call_id="tool-structured-1",
            tool="Bash",
            state=ToolStateRunning(
                input={"command": "echo hi"},
                title="Run command",
                metadata={
                    "detail_kind": "shell",
                    "output_file": str(live_output),
                },
                time=TimeStartOnly(start=1),
            ),
        )
        await Bus.publish(BusEvents.MessagePartUpdated, MessagePartUpdatedPayload(part=running))

        completed = running.model_copy(update={
            "state": ToolStateCompleted(
                input={"command": "echo hi"},
                output="wrote artifacts",
                title="Run command",
                metadata={"output_path": str(full_output)},
                attachments=[
                    FilePart(
                        id="attachment-image",
                        message_id=assistant.id,
                        session_id=prompt_input.session_id,
                        mime="image/png",
                        filename="artifact.png",
                        url="data:image/png;base64,aGVsbG8=",
                    ),
                ],
                time=TimeRangeCompacted(start=1, end=2),
            )
        })
        await Bus.publish(BusEvents.MessagePartUpdated, MessagePartUpdatedPayload(part=completed))

        assistant.finish = "stop"
        assistant.time.completed = 3
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))
    client.updates.clear()

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[text_block("run the command")],
    )

    tool_starts = [
        update.model_dump(mode="json", by_alias=True)
        for _, update in client.updates
        if isinstance(update, ToolCallStart)
    ]
    tool_progress = [
        update.model_dump(mode="json", by_alias=True)
        for _, update in client.updates
        if isinstance(update, ToolCallProgress)
    ]

    assert prompt_response.stop_reason == "end_turn"
    assert any(
        item["type"] == "content"
        and item["content"]["type"] == "resource_link"
        and item["content"]["uri"] == live_output.as_uri()
        for item in tool_starts[0]["content"]
    )
    assert any(
        item["type"] == "content"
        and item["content"]["type"] == "image"
        and item["content"]["mimeType"] == "image/png"
        for item in tool_progress[-1]["content"]
    )
    assert any(
        item["type"] == "content"
        and item["content"]["type"] == "resource_link"
        and item["content"]["uri"] == full_output.as_uri()
        for item in tool_progress[-1]["content"]
    )
    assert any(
        item["type"] == "content"
        and item["content"]["type"] == "text"
        and item["content"]["text"] == "wrote artifacts"
        for item in tool_progress[-1]["content"]
    )


@pytest.mark.asyncio
async def test_prompt_accepts_resource_blocks(tmp_path, monkeypatch: pytest.MonkeyPatch, runtime_stubs) -> None:
    seen_parts: list[object] = []

    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        seen_parts.extend(prompt_input.parts)
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        assistant.finish = "stop"
        assistant.time.completed = 1
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[
            resource_link_block("Spec", "file:///tmp/spec.md"),
            resource_block(acp.embedded_text_resource("memory://note", "Inline note")),
        ],
    )

    assert prompt_response.stop_reason == "end_turn"
    assert any(isinstance(part, FilePart) for part in seen_parts)
    assert any(isinstance(part, TextPart) and "Inline note" in part.text for part in seen_parts)


@pytest.mark.asyncio
async def test_prompt_accepts_image_and_audio_blocks(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    seen_parts: list[object] = []

    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        seen_parts.extend(prompt_input.parts)
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        assistant.finish = "stop"
        assistant.time.completed = 1
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[
            acp.image_block("aGVsbG8=", "image/png", uri="file:///tmp/diagram.png"),
            acp.audio_block("YmVlcA==", "audio/mpeg"),
        ],
    )

    assert prompt_response.stop_reason == "end_turn"
    assert any(
        isinstance(part, FilePart)
        and part.mime == "image/png"
        and part.filename == "diagram.png"
        and part.url == "data:image/png;base64,aGVsbG8="
        for part in seen_parts
    )
    assert any(
        isinstance(part, FilePart)
        and part.mime == "audio/mpeg"
        and part.url == "data:audio/mpeg;base64,YmVlcA=="
        for part in seen_parts
    )
    assert any(
        isinstance(part, TextPart) and "Audio input provided" in part.text
        for part in seen_parts
    )


@pytest.mark.asyncio
async def test_prompt_infers_image_mime_for_file_resource_links(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    seen_parts: list[object] = []

    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        seen_parts.extend(prompt_input.parts)
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        assistant.finish = "stop"
        assistant.time.completed = 1
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    image_path = tmp_path / "diagram.png"
    image_path.write_bytes(b"\x89PNG\r\n\x1a\n")

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[
            resource_link_block("diagram.png", image_path.as_uri()),
        ],
    )

    assert prompt_response.stop_reason == "end_turn"
    assert any(
        isinstance(part, FilePart)
        and part.mime == "image/png"
        and part.filename == "diagram.png"
        and part.url == image_path.as_uri()
        for part in seen_parts
    )


@pytest.mark.asyncio
async def test_prompt_accepts_embedded_blob_resources(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    seen_parts: list[object] = []

    async def _fake_prompt(prompt_input: PromptInput) -> MessageWithParts:
        seen_parts.extend(prompt_input.parts)
        assistant = _assistant_message(prompt_input.session_id, Instance.directory())
        assistant.finish = "stop"
        assistant.time.completed = 1
        return MessageWithParts(info=assistant, parts=[])

    monkeypatch.setattr(SessionPrompt, "prompt", _fake_prompt)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)
    session_response = await server.new_session(cwd=str(tmp_path.resolve()))

    prompt_response = await server.prompt(
        session_id=session_response.session_id,
        prompt=[
            acp.resource_block(acp.embedded_blob_resource(
                "file:///tmp/report.pdf",
                "cGRm",
                mime_type="application/pdf",
            )),
            acp.resource_block(acp.embedded_blob_resource(
                "file:///tmp/diagram.png",
                "aGVsbG8=",
                mime_type="image/png",
            )),
        ],
    )

    assert prompt_response.stop_reason == "end_turn"
    assert any(
        isinstance(part, FilePart)
        and part.mime == "application/pdf"
        and part.filename == "report.pdf"
        and part.url == "data:application/pdf;base64,cGRm"
        for part in seen_parts
    )
    assert any(
        isinstance(part, TextPart) and "report.pdf" in part.text
        for part in seen_parts
    )
    assert any(
        isinstance(part, FilePart)
        and part.mime == "image/png"
        and part.filename == "diagram.png"
        and part.url == "data:image/png;base64,aGVsbG8="
        for part in seen_parts
    )


@pytest.mark.asyncio
async def test_load_session_replays_user_file_parts_as_native_multimodal_blocks(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    runtime_stubs,
) -> None:
    cwd = str(tmp_path.resolve())
    bootstrap_server = DemoACPServer(response_delay_seconds=0)
    created = await bootstrap_server.new_session(cwd=cwd)

    history = [
        MessageWithParts(
            info=UserMessage(
                id="user-1",
                session_id=created.session_id,
                agent="build",
                model=MessageModel(provider_id="test", model_id="demo"),
                time=TimeCreated(created=1),
            ),
            parts=[
                FilePart(
                    id="user-image-1",
                    message_id="user-1",
                    session_id=created.session_id,
                    mime="image/png",
                    filename="diagram.png",
                    url="data:image/png;base64,aGVsbG8=",
                ),
                FilePart(
                    id="user-file-1",
                    message_id="user-1",
                    session_id=created.session_id,
                    mime="application/pdf",
                    filename="report.pdf",
                    url="data:application/pdf;base64,cGRm",
                ),
            ],
        ),
    ]

    async def _stream(self: DemoACPServer, session_id: str) -> list[MessageWithParts]:
        assert session_id == created.session_id
        return history

    monkeypatch.setattr(DemoACPServer, "_stream_runtime_session_messages", _stream)

    client = RecordingClient()
    server = DemoACPServer(response_delay_seconds=0)
    server.on_connect(client)

    loaded = await server.load_session(cwd=cwd, session_id=created.session_id)

    assert loaded is not None
    replay_updates = [update for _, update in client.updates if isinstance(update, UserMessageChunk)]

    assert len(replay_updates) == 2
    assert replay_updates[0].content.type == "image"
    assert replay_updates[0].content.mime_type == "image/png"
    assert replay_updates[0].content.data == "aGVsbG8="
    assert replay_updates[1].content.type == "resource"
    assert replay_updates[1].content.resource.mime_type == "application/pdf"
    assert replay_updates[1].content.resource.blob == "cGRm"
    assert replay_updates[1].content.resource.uri == "report.pdf"

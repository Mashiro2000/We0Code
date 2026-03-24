from __future__ import annotations

from typing import Any, cast

from we0_agent.common.domain.entities.permission import PermissionRequest
from we0_agent.new_ui.bridge_snapshot import (
    BridgeChoiceSnapshot,
    BridgeCommandSnapshot,
    BridgeStreamSnapshot,
    LiveBridgeSnapshot,
    PromptBridgeSnapshot,
)
from we0_agent.new_ui.interaction_stack import PanelSurfaceKind
from we0_agent.new_ui.shell_adapter import ShellLiveViewAdapter, ShellPromptSessionAdapter
from we0_agent.new_ui.spec import LiveOverlayKind
from we0_agent.ui.mcp_panel import McpPanelSnapshot, McpSection, McpServerItem
from we0_agent.ui.prompt_permission_panel import PromptPermissionPanel
from we0_agent.ui.tasks.models import TaskItem, TaskSnapshot
from we0_agent.ui.visualize import _PermissionPanel


class _TaskStoreStub:
    def __init__(self, *, snapshot: TaskSnapshot, shell_output: tuple[tuple[str, ...], int]) -> None:
        self._snapshot = snapshot
        self._shell_output = shell_output

    def build_snapshot(self) -> TaskSnapshot:
        return self._snapshot

    def read_shell_output(self, _path: str) -> tuple[tuple[str, ...], int]:
        return self._shell_output


def test_prompt_bridge_snapshot_extracts_typed_panel_state() -> None:
    adapter = ShellPromptSessionAdapter(session_id_provider=lambda: "prompt-session")
    adapter._legacy._prompt_permission_panel = PromptPermissionPanel(
        PermissionRequest(
            id="perm-1",
            session_id="prompt-session",
            permission="edit",
            patterns=["src/app.py"],
            message="Need to patch the file.",
        )
    )

    snapshot = adapter._bridge.snapshot()

    assert isinstance(snapshot, PromptBridgeSnapshot)
    assert snapshot.panel_kind == PanelSurfaceKind.PROMPT_PERMISSION
    assert isinstance(snapshot.panel, BridgeChoiceSnapshot)
    assert snapshot.panel.widget_id == "prompt-panel-permission"
    assert snapshot.external_input_message == ""


def test_live_bridge_snapshot_extracts_overlay_lane_and_overlay_widget() -> None:
    adapter = ShellLiveViewAdapter(session_id="live-session", interactive_keyboard=True)
    adapter._legacy._enqueue_overlay(
        "permission",
        _PermissionPanel(
            call_id="perm-1",
            permission="edit",
            patterns=["src/app.py"],
            message="Need permission",
        ),
    )
    adapter._legacy.show_btw("What is happening?")

    snapshot = adapter._bridge.snapshot()

    assert isinstance(snapshot, LiveBridgeSnapshot)
    assert snapshot.overlay_lane.active is not None
    assert snapshot.overlay_lane.active.kind == LiveOverlayKind.PERMISSION
    assert len(snapshot.overlay_lane.queued) == 1
    assert isinstance(snapshot.overlay, (BridgeChoiceSnapshot, BridgeStreamSnapshot))
    assert snapshot.overlay.widget_id == "live-overlay-permission"


def test_prompt_bridge_snapshot_extracts_task_shell_detail_panel_state() -> None:
    adapter = ShellPromptSessionAdapter(session_id_provider=lambda: "prompt-session")
    task_panel = adapter._legacy._task_panel
    item = TaskItem(
        key="shell:1",
        kind="shell",
        id="1",
        title="pytest -q",
        status="running",
        duration=12.0,
        output_file="/tmp/pytest.log",
        command="pytest -q",
    )
    task_panel._controller.open()
    task_panel._detail_key = item.key
    task_panel._selected_key = item.key
    task_panel._store = cast(
        Any,
        _TaskStoreStub(
            snapshot=TaskSnapshot(shells=(item,), agents=()),
            shell_output=(("line 1", "line 2"), 2),
        ),
    )

    snapshot = adapter._bridge.snapshot()

    assert isinstance(snapshot.panel, BridgeCommandSnapshot)
    assert snapshot.panel.view_kind == "tasks_shell_detail"
    assert snapshot.panel.header_lines[0] == "  Shell details"
    assert "╭" in snapshot.panel.detail_text


def test_prompt_bridge_snapshot_groups_task_list_by_kind() -> None:
    adapter = ShellPromptSessionAdapter(session_id_provider=lambda: "prompt-session")
    task_panel = adapter._legacy._task_panel
    shell_item = TaskItem(
        key="shell:1",
        kind="shell",
        id="1",
        title="pytest -q",
        status="running",
        duration=12.0,
        output_file="/tmp/pytest.log",
        command="pytest -q",
    )
    agent_item = TaskItem(
        key="agent:1",
        kind="agent",
        id="1",
        title="Review changes",
        status="running",
        duration=8.0,
        output_file="/tmp/agent.log",
        agent_type="reviewer",
    )
    task_panel._controller.open()
    task_panel._selected_key = shell_item.key
    task_panel._store = cast(
        Any,
        _TaskStoreStub(
            snapshot=TaskSnapshot(shells=(shell_item,), agents=(agent_item,)),
            shell_output=((), 0),
        ),
    )

    snapshot = adapter._bridge.snapshot()

    assert isinstance(snapshot.panel, BridgeCommandSnapshot)
    assert snapshot.panel.view_kind == "tasks_list"
    assert snapshot.panel.items[0].section_title == "    Bashes (1)"
    assert snapshot.panel.items[1].section_title == "    Local agents (1)"
    assert snapshot.panel.items[0].line_style == "fg:#ffffff"
    assert "ctrl+f to stop all agents" in snapshot.panel.footer_hint


def test_prompt_bridge_snapshot_extracts_mcp_detail_panel_state() -> None:
    adapter = ShellPromptSessionAdapter(session_id_provider=lambda: "prompt-session")
    mcp_panel = adapter._legacy._mcp_panel
    item = McpServerItem(
        key="filesystem",
        name="filesystem",
        transport_kind="stdio",
        enabled=True,
        is_builtin=False,
        status="connected",
        status_text="✔ connected",
        status_style="fg:#34d399",
        active_tool_count=2,
        total_tool_count=2,
        command="uvx",
        args=("mcp-server",),
        tools=("read", "write"),
    )
    mcp_panel._controller.open()
    mcp_panel._snapshot = McpPanelSnapshot(items=(item,))
    mcp_panel._selected_key = item.key
    mcp_panel._view = "detail"
    mcp_panel._selected_action_index = 1

    snapshot = adapter._bridge.snapshot()

    assert isinstance(snapshot.panel, BridgeCommandSnapshot)
    assert snapshot.panel.view_kind == "mcp_detail"
    assert snapshot.panel.header_lines[0] == "  filesystem MCP Server"
    assert snapshot.panel.items[1].label == "2. Reconnect"


def test_prompt_bridge_snapshot_groups_mcp_list_by_transport() -> None:
    adapter = ShellPromptSessionAdapter(session_id_provider=lambda: "prompt-session")
    mcp_panel = adapter._legacy._mcp_panel
    stdio_item = McpServerItem(
        key="filesystem",
        name="filesystem",
        transport_kind="stdio",
        enabled=True,
        is_builtin=False,
        status="connected",
        status_text="✔ connected",
        status_style="fg:#34d399",
        tools=("read",),
    )
    builtin_item = McpServerItem(
        key="apply_patch",
        name="apply_patch",
        transport_kind="builtin",
        enabled=True,
        is_builtin=True,
        status="connected",
        status_text="✔ connected",
        status_style="fg:#34d399",
    )
    mcp_panel._controller.open()
    mcp_panel._snapshot = McpPanelSnapshot(
        sections=(
            McpSection(title="stdio", items=(stdio_item,)),
            McpSection(title="builtin", items=(builtin_item,)),
        ),
        items=(stdio_item, builtin_item),
    )
    mcp_panel._selected_key = stdio_item.key

    snapshot = adapter._bridge.snapshot()

    assert isinstance(snapshot.panel, BridgeCommandSnapshot)
    assert snapshot.panel.view_kind == "mcp_list"
    assert snapshot.panel.header_lines[-1] == "  mcp"
    assert snapshot.panel.items[0].section_title == "    stdio"
    assert snapshot.panel.items[1].section_title == "  builtin"
    assert snapshot.panel.items[0].line_style == "fg:#34d399"

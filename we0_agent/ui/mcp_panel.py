from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal

from prompt_toolkit.formatted_text import FormattedText

from we0_agent.core.mcp.mcp_config_loader import (
    BuiltinMCPServer,
    EnhancedRemoteMCPServer,
    EnhancedStdioMCPServer,
    clear_mcp_config_loader_cache,
    get_mcp_config_loader,
)
from we0_agent.core.mcp.mcp_manager import MCPServerManager
from we0_agent.core.mcp.project_config_store import MCPProjectConfigStore
from we0_agent.ui.layout import InputFrameRenderer
from we0_agent.ui.panel_search import (
    SEARCH_BOX_LINE_COUNT,
    PanelSearchRenderer,
    PanelSearchState,
)

McpView = Literal["list", "detail", "tools"]
McpTransportKind = Literal["builtin", "stdio", "sse", "http"]
MCP_SECTION_ORDER: list[str] = ["stdio", "sse", "http", "builtin"]


@dataclass(slots=True)
class McpPanelController:
    _open: bool = False

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False

    @property
    def is_open(self) -> bool:
        return self._open


@dataclass(slots=True, frozen=True)
class McpServerItem:
    key: str
    name: str
    transport_kind: McpTransportKind
    enabled: bool
    is_builtin: bool
    status: str
    status_text: str
    status_style: str
    active_tool_count: int = 0
    total_tool_count: int = 0
    error: str | None = None
    command: str | None = None
    args: tuple[str, ...] = ()
    url: str | None = None
    tools: tuple[str, ...] = ()


@dataclass(slots=True, frozen=True)
class McpSection:
    title: str
    items: tuple[McpServerItem, ...]


@dataclass(slots=True, frozen=True)
class McpPanelSnapshot:
    sections: tuple[McpSection, ...] = ()
    items: tuple[McpServerItem, ...] = ()

    @property
    def total_count(self) -> int:
        return len(self.items)


class McpPanelActions:
    @staticmethod
    def _require_server(server_name: str) -> None:
        config = get_mcp_config_loader()
        if config.get_server(server_name) is None:
            raise ValueError(f'Unknown MCP server "{server_name}"')

    @staticmethod
    async def set_enabled(server_name: str, enabled: bool) -> str:
        McpPanelActions._require_server(server_name)
        MCPProjectConfigStore.set_server_enabled(server_name, enabled)
        clear_mcp_config_loader_cache()
        await MCPServerManager.reload()
        verb = "Enabled" if enabled else "Disabled"
        return f"{verb} {server_name}"

    @staticmethod
    async def reconnect(server_name: str) -> str:
        McpPanelActions._require_server(server_name)
        clear_mcp_config_loader_cache()
        await MCPServerManager.reload()
        return f"Reconnected {server_name}"


class McpPanel:
    def __init__(
            self,
            controller: McpPanelController,
            *,
            notify: Callable[[str], None],
            input_frame: InputFrameRenderer | None = None,
    ) -> None:
        self._controller = controller
        self._notify = notify
        self._input_frame = input_frame or InputFrameRenderer()
        self._snapshot = McpPanelSnapshot()
        self._list_search = PanelSearchState()
        self._selected_key: str | None = None
        self._view: McpView = "list"
        self._selected_action_index = 0
        self._selected_tool_index = 0

    @property
    def is_open(self) -> bool:
        return self._controller.is_open

    @property
    def view(self) -> McpView:
        return self._view

    @property
    def in_detail(self) -> bool:
        return self._view in {"detail", "tools"}

    @property
    def is_searchable(self) -> bool:
        return self._view == "list"

    @property
    def is_search_active(self) -> bool:
        return self._list_search.active if self.is_searchable else False

    def open(self) -> None:
        self._controller.open()
        self._list_search.reset()
        self._ensure_selection()

    def close(self) -> None:
        self._controller.close()
        self._list_search.reset()
        self._view = "list"
        self._selected_action_index = 0
        self._selected_tool_index = 0

    async def refresh(self) -> bool:
        previous_snapshot = self._snapshot
        self._snapshot = await build_mcp_snapshot()
        self._ensure_selection()
        return self._snapshot != previous_snapshot

    def move(self, delta: int) -> None:
        if self._view == "list":
            items = self._visible_items()
            if not items:
                return
            current_index = self._selected_index(items)
            self._selected_key = items[max(0, min(len(items) - 1, current_index + delta))].key
            return

        if self._view == "detail":
            actions = self._detail_actions()
            if not actions:
                return
            self._selected_action_index = max(0, min(len(actions) - 1, self._selected_action_index + delta))
            return

        item = self.current_item()
        tools = item.tools if item is not None else ()
        if not tools:
            return
        self._selected_tool_index = max(0, min(len(tools) - 1, self._selected_tool_index + delta))

    def open_detail(self) -> None:
        if self.current_item() is None:
            self._notify("No MCP servers configured")
            return
        self._view = "detail"
        self._list_search.deactivate()
        self._selected_action_index = 0

    async def activate_selected(self) -> None:
        item = self.current_item()
        if item is None:
            self._notify("No MCP servers configured")
            return

        if self._view == "list":
            self.open_detail()
            return

        if self._view == "tools":
            return

        actions = self._detail_actions()
        if not actions:
            return
        action = actions[self._selected_action_index][0]
        if action == "tools":
            self._view = "tools"
            self._selected_tool_index = 0
            return
        if action == "reconnect":
            self._notify(await McpPanelActions.reconnect(item.name))
            await self.refresh()
            return
        if action == "enable":
            self._notify(await McpPanelActions.set_enabled(item.name, True))
            await self.refresh()
            return
        if action == "disable":
            self._notify(await McpPanelActions.set_enabled(item.name, False))
            await self.refresh()

    def go_back(self) -> None:
        if self._view == "tools":
            self._view = "detail"
            return
        if self._view == "detail":
            self._view = "list"
            return
        self.close()

    def start_search(self) -> None:
        if not self.is_searchable:
            return
        self._list_search.activate()
        self._ensure_selection()

    def accept_search_selection(self) -> None:
        if not self.is_searchable:
            return
        self._list_search.deactivate()
        self._ensure_selection()

    def clear_search(self) -> bool:
        if not self.is_searchable:
            return False
        if self._list_search.has_query:
            self._list_search.clear()
            self._ensure_selection()
            return True
        if self._list_search.active:
            self._list_search.deactivate()
            return True
        return False

    def search_input(self, char: str) -> None:
        if not self.is_searchable:
            return
        self._list_search.activate()
        self._list_search.input(char)
        self._ensure_selection()

    def search_backspace(self) -> None:
        if not self.is_searchable:
            return
        if self._list_search.query:
            self._list_search.backspace()
            self._ensure_selection()
            return
        self._list_search.deactivate()

    def current_item(self) -> McpServerItem | None:
        if self._selected_key is None and self._view == "list":
            return None
        for item in self._snapshot.items:
            if item.key == self._selected_key:
                return item
        if self._snapshot.items:
            return self._snapshot.items[0]
        return None

    def render(self, *, width: int, height: int, toast_text: str = "") -> FormattedText:
        if self._view == "detail":
            return self._render_detail(width=width, height=height, toast_text=toast_text)
        if self._view == "tools":
            return self._render_tools(width=width, height=height, toast_text=toast_text)
        return self._render_list(width=width, height=height, toast_text=toast_text)

    def _ensure_selection(self) -> None:
        items = self._snapshot.items
        if not items:
            self._selected_key = None
            self._view = "list"
            self._selected_action_index = 0
            self._selected_tool_index = 0
            return
        visible_items = self._visible_items()
        visible_keys = {item.key for item in visible_items}
        all_keys = {item.key for item in items}
        if self._view == "list":
            if not visible_items:
                self._selected_key = None
            elif self._selected_key not in visible_keys:
                self._selected_key = visible_items[0].key
        elif self._selected_key not in all_keys:
            self._selected_key = items[0].key
        if self._view == "tools":
            item = self.current_item()
            tools = item.tools if item is not None else ()
            if not tools:
                self._selected_tool_index = 0
            else:
                self._selected_tool_index = min(self._selected_tool_index, len(tools) - 1)

    def _selected_index(self, items: tuple[McpServerItem, ...]) -> int:
        if not items:
            return 0
        for idx, item in enumerate(items):
            if item.key == self._selected_key:
                return idx
        return 0

    def _detail_actions(self) -> list[tuple[str, str]]:
        item = self.current_item()
        if item is None:
            return []
        actions: list[tuple[str, str]] = [("tools", "View tools")]
        if not item.is_builtin and item.enabled:
            actions.append(("reconnect", "Reconnect"))
        actions.append(("disable" if item.enabled else "enable", "Disable" if item.enabled else "Enable"))
        return actions

    def _render_list(self, *, width: int, height: int, toast_text: str) -> FormattedText:
        lines: list[tuple[str, str]] = []
        focus_line: int | None = None
        if toast_text:
            lines.append(("fg:#9ca3af", toast_text))
            lines.append(("", ""))
        PanelSearchRenderer.append_search_box(
            lines,
            width=width,
            state=self._list_search,
            placeholder="servers",
        )
        lines.append(("bold fg:#ffffff", "  Manage MCP servers"))
        lines.append(
            ("fg:#d1d5db", f"  {self._snapshot.total_count} server" + ("s" if self._snapshot.total_count != 1 else "")))
        visible_items = self._visible_items()
        visible_keys = {item.key for item in visible_items}
        remote_sections = [section for section in self._snapshot.sections if section.title in {"stdio", "sse", "http"}]
        builtin_sections = [section for section in self._snapshot.sections if section.title == "builtin"]

        if remote_sections:
            lines.append(("", ""))
            lines.append(("bold fg:#d1d5db", "  mcp"))
            for section in remote_sections:
                section_items = tuple(item for item in section.items if item.key in visible_keys)
                if not section_items:
                    continue
                lines.append(("", ""))
                lines.append(("fg:#9ca3af", f"    {section.title}"))
                for item in section_items:
                    prefix = "❯ " if item.key == self._selected_key else "  "
                    style = "bold fg:#4fc3f7" if item.key == self._selected_key else item.status_style
                    lines.append((style, f"  {prefix}{item.name} · {item.status_text}"))
                    if item.key == self._selected_key:
                        focus_line = len(lines) - 1

        for section in builtin_sections:
            section_items = tuple(item for item in section.items if item.key in visible_keys)
            if not section_items:
                continue
            lines.append(("", ""))
            lines.append(("bold fg:#d1d5db", "  builtin"))
            for item in section_items:
                prefix = "❯ " if item.key == self._selected_key else "  "
                style = "bold fg:#4fc3f7" if item.key == self._selected_key else item.status_style
                lines.append((style, f"  {prefix}{item.name} · {item.status_text}"))
                if item.key == self._selected_key:
                    focus_line = len(lines) - 1
        if not self._snapshot.items:
            lines.append(("", ""))
            lines.append(("fg:#9ca3af", "  No MCP servers configured"))
        elif not visible_items:
            lines.append(("", ""))
            lines.append(("fg:#9ca3af", "  No matching MCP servers"))
        return _compose_panel(
            width=width,
            height=height,
            input_frame=self._input_frame,
            lines=lines,
            hint="↑↓ to navigate · Enter to inspect · / to search · Esc to cancel",
            focus_line=focus_line,
            pinned_top_line_count=SEARCH_BOX_LINE_COUNT,
        )

    def _visible_items(self) -> tuple[McpServerItem, ...]:
        return tuple(
            item
            for item in self._snapshot.items
            if self._list_search.matches(
                item.name,
                item.transport_kind,
                item.status,
                item.status_text,
                item.command,
                item.url,
            )
        )

    def _render_detail(self, *, width: int, height: int, toast_text: str) -> FormattedText:
        item = self.current_item()
        lines: list[tuple[str, str]] = []
        focus_line: int | None = None
        if toast_text:
            lines.append(("fg:#9ca3af", toast_text))
            lines.append(("", ""))
        if item is None:
            lines.append(("fg:#9ca3af", "  No MCP server selected"))
            return _compose_panel(
                width=width,
                height=height,
                input_frame=self._input_frame,
                lines=lines,
                hint="Esc to back",
            )

        title = f"{item.name} MCP Server" if not item.is_builtin else item.name
        lines.append(("bold fg:#ffffff", f"  {title}"))
        lines.append(("", ""))
        lines.append(("fg:#d1d5db", f"  Status: {item.status_text}"))
        lines.append(("fg:#d1d5db", f"  Type: {item.transport_kind}"))
        if item.command:
            lines.append(("fg:#d1d5db", f"  Command: {item.command}"))
        if item.args:
            lines.append(("fg:#d1d5db", f"  Args: {' '.join(item.args)}"))
        if item.url:
            lines.append(("fg:#d1d5db", f"  URL: {item.url}"))
        lines.append((
            "fg:#d1d5db",
            f"  Tools: {item.active_tool_count if item.active_tool_count else len(item.tools)}"
            + (" tools" if (item.active_tool_count if item.active_tool_count else len(item.tools)) != 1 else " tool"),
        ))
        if item.error:
            lines.append(("fg:#fca5a5", f"  Error: {item.error}"))
        lines.append(("", ""))
        for index, (_action, label) in enumerate(self._detail_actions(), start=1):
            focused = self._selected_action_index == index - 1
            prefix = "❯" if focused else " "
            style = "bold fg:#4fc3f7" if focused else "fg:#d1d5db"
            lines.append((style, f"  {prefix} {index}. {label}"))
            if focused:
                focus_line = len(lines) - 1
        return _compose_panel(
            width=width,
            height=height,
            input_frame=self._input_frame,
            lines=lines,
            hint="↑↓ to navigate · Enter to select · Esc to back",
            focus_line=focus_line,
        )

    def _render_tools(self, *, width: int, height: int, toast_text: str) -> FormattedText:
        item = self.current_item()
        lines: list[tuple[str, str]] = []
        focus_line: int | None = None
        if toast_text:
            lines.append(("fg:#9ca3af", toast_text))
            lines.append(("", ""))
        if item is None:
            lines.append(("fg:#9ca3af", "  No MCP server selected"))
            return _compose_panel(
                width=width,
                height=height,
                input_frame=self._input_frame,
                lines=lines,
                hint="Esc to back",
            )
        lines.append(("bold fg:#ffffff", f"  Tools for {item.name}"))
        lines.append(("fg:#d1d5db", f"  {len(item.tools)} tool" + ("s" if len(item.tools) != 1 else "")))
        lines.append(("", ""))
        if not item.tools:
            lines.append(("fg:#9ca3af", "  No tool metadata available"))
        else:
            for index, tool_name in enumerate(item.tools, start=1):
                focused = self._selected_tool_index == index - 1
                prefix = "❯" if focused else "·"
                style = "bold fg:#4fc3f7" if focused else "fg:#d1d5db"
                lines.append((style, f"  {prefix} {index}. {tool_name}"))
                if focused:
                    focus_line = len(lines) - 1
        return _compose_panel(
            width=width,
            height=height,
            input_frame=self._input_frame,
            lines=lines,
            hint="↑↓ to navigate · Esc to back",
            focus_line=focus_line,
        )


async def build_mcp_snapshot() -> McpPanelSnapshot:
    config = get_mcp_config_loader()
    tools_by_server = await _loaded_tools_by_server()
    sections: list[McpSection] = []
    buckets: dict[str, list[McpServerItem]] = {
        "builtin": [],
        "stdio": [],
        "sse": [],
        "http": [],
    }

    for server_name, server_config in config.mcpServers.items():
        tool_names = tuple(tools_by_server.get(server_name, ()))
        runtime = MCPServerManager.get_runtime_status(server_name)
        enabled = bool(server_config.enabled)
        if not enabled:
            status = "disabled"
            status_text = "○ disabled"
            status_style = "fg:#9ca3af"
        elif runtime is None:
            status = "unknown"
            status_text = "… unknown"
            status_style = "fg:#fbbf24"
        elif runtime.state == "connecting":
            status = "connecting"
            status_text = "◌ connecting…"
            status_style = "fg:#fbbf24"
        elif runtime.state == "connected":
            status = "connected"
            status_text = "✔ connected"
            status_style = "fg:#34d399"
        elif runtime.state == "failed":
            status = "failed"
            status_text = "✖ failed"
            status_style = "fg:#fca5a5"
        else:
            status = runtime.state
            status_text = runtime.state
            status_style = "fg:#d1d5db"

        if isinstance(server_config, BuiltinMCPServer):
            item = McpServerItem(
                key=server_name,
                name=server_name,
                transport_kind="builtin",
                enabled=enabled,
                is_builtin=True,
                status=status,
                status_text=status_text,
                status_style=status_style,
                active_tool_count=runtime.active_tool_count if runtime is not None else len(tool_names),
                total_tool_count=runtime.total_tool_count if runtime is not None else len(tool_names),
                error=None if runtime is None else runtime.error,
                tools=tool_names,
            )
            buckets["builtin"].append(item)
            continue

        if isinstance(server_config, EnhancedStdioMCPServer):
            transport_kind: McpTransportKind = "stdio"
            bucket_name = "stdio"
            command = server_config.command
            args = tuple(server_config.args)
            url = None
        elif isinstance(server_config, EnhancedRemoteMCPServer):
            transport = (server_config.transport or "").strip().lower()
            transport_kind = "sse" if transport == "sse" else "http"
            bucket_name = "sse" if transport_kind == "sse" else "http"
            command = None
            args = ()
            url = server_config.url
        else:
            continue

        item = McpServerItem(
            key=server_name,
            name=server_name,
            transport_kind=transport_kind,
            enabled=enabled,
            is_builtin=False,
            status=status,
            status_text=status_text,
            status_style=status_style,
            active_tool_count=runtime.active_tool_count if runtime is not None else len(tool_names),
            total_tool_count=runtime.total_tool_count if runtime is not None else len(tool_names),
            error=None if runtime is None else runtime.error,
            command=command,
            args=args,
            url=url,
            tools=tool_names,
        )
        buckets[bucket_name].append(item)

    for title in MCP_SECTION_ORDER:
        section_items = tuple(buckets[title])
        if section_items:
            sections.append(McpSection(title=title, items=section_items))

    ordered_items = [item for section in sections for item in section.items]
    return McpPanelSnapshot(sections=tuple(sections), items=tuple(ordered_items))


async def _loaded_tools_by_server() -> dict[str, tuple[str, ...]]:
    config = get_mcp_config_loader()
    try:
        all_tools = await MCPServerManager.get_tools()
    except Exception:
        return {}

    grouped: dict[str, list[str]] = {}
    for server_name, server_config in config.mcpServers.items():
        names: list[str] = []
        mounted_prefix = MCPServerManager.get_tool_name_prefix(server_name, server_config)
        if isinstance(server_config, BuiltinMCPServer):
            own_names = MCPServerManager.get_module_tool_names(server_config.module)
            for tool in all_tools:
                if tool.name not in own_names:
                    continue
                bare_name = tool.name
                if mounted_prefix and bare_name.startswith(mounted_prefix):
                    bare_name = bare_name[len(mounted_prefix):]
                names.append(bare_name)
        else:
            for tool in all_tools:
                if not tool.name.startswith(mounted_prefix):
                    continue
                names.append(tool.name[len(mounted_prefix):])
        grouped[server_name] = sorted(set(names))
    return {key: tuple(value) for key, value in grouped.items()}


def _compose_panel(
        *,
        width: int,
        height: int,
        input_frame: InputFrameRenderer,
        lines: list[tuple[str, str]],
        hint: str,
        focus_line: int | None = None,
        pinned_top_line_count: int = 0,
) -> FormattedText:
    visible_lines = _scroll_lines(
        lines=lines,
        max_lines=_panel_body_window_size(height),
        focus_line=focus_line,
        pinned_top_line_count=pinned_top_line_count,
    )
    parts: list[tuple[str, str]] = []
    parts.extend((fragment[0], fragment[1]) for fragment in input_frame.render_top_border_formatted(width))
    if visible_lines:
        parts.append(("", "\n"))
        for index, (style, line) in enumerate(visible_lines):
            parts.append((style, _truncate(line, width)))
            if index != len(visible_lines) - 1:
                parts.append(("", "\n"))
    parts.append(("", "\n\n"))
    parts.append(("fg:#6b7280", _truncate(f"  {hint}", width)))
    return FormattedText(parts)


def _panel_body_window_size(height: int) -> int:
    return min(18, max(height - 6, 3))


def _scroll_lines(
        *,
        lines: list[tuple[str, str]],
        max_lines: int,
        focus_line: int | None,
        pinned_top_line_count: int = 0,
) -> list[tuple[str, str]]:
    if len(lines) <= max_lines:
        return lines

    if 0 < pinned_top_line_count < max_lines:
        pinned = lines[:pinned_top_line_count]
        body_lines = lines[pinned_top_line_count:]
        if not body_lines:
            return pinned[:max_lines]
        body_window = max_lines - pinned_top_line_count
        body_focus = None
        if focus_line is not None and focus_line >= pinned_top_line_count:
            body_focus = focus_line - pinned_top_line_count
        body_visible = _scroll_lines(
            lines=body_lines,
            max_lines=body_window,
            focus_line=body_focus,
            pinned_top_line_count=0,
        )
        return list(pinned) + body_visible

    target = 0 if focus_line is None else max(0, min(focus_line, len(lines) - 1))
    start = max(0, min(target - max_lines // 2, len(lines) - max_lines))
    end = start + max_lines

    visible = list(lines[start:end])
    if start > 0 and visible:
        visible[0] = ("fg:#6b7280", "  ↑")
    if end < len(lines) and visible:
        visible[-1] = ("fg:#6b7280", "  ↓")
    return visible


def _truncate(text: str, width: int) -> str:
    limit = max(width, 1)
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:1]
    return text[: limit - 1] + "…"

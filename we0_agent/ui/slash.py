import asyncio
import shlex
import shutil
from collections.abc import Awaitable, Callable, Coroutine, Iterable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from prompt_toolkit.enums import EditingMode
from prompt_toolkit.formatted_text import FormattedText
from pydantic import BaseModel, ConfigDict, Field
from rich import box
from rich.console import Group, RenderableType
from rich.live import Live
from rich.panel import Panel
from rich.text import Text
from sqlmodel import col

from we0_agent.common.domain.entities.bus_message import SessionInfo
from we0_agent.core.commands import SlashCommandParser
from we0_agent.core.project.instance import Instance
from we0_agent.core.provider.provider_config_service import ProviderConfigService
from we0_agent.core.provider.model_provider import ModelCardManager, model_card_manager
from we0_agent.core.session.message import FileDiff, MessageModel, TextPart, UserMessage
from we0_agent.core.session.revert import SessionRevert
from we0_agent.core.session.session import MessageWithParts, Session
from we0_agent.ui.clipboard import read_clipboard_text
from we0_agent.ui.console import console
from we0_agent.ui.config_panel import ConfigPanel, ConfigPanelController
from we0_agent.ui.keyboard import KeyboardListener, KeyEvent, KeyInput
from we0_agent.ui.mcp_panel import McpPanel, McpPanelController
from we0_agent.ui.provider_panel import ProviderPanel, ProviderPanelController
from we0_agent.ui.panel_search import PanelSearchRenderer, PanelSearchState
from we0_agent.ui.transcript import repaint_session_transcript, reset_terminal_view
from we0_agent.ui.welcome import print_welcome_card

if TYPE_CHECKING:
    from we0_agent.ui.btw_panel import BtwPanel
    from we0_agent.ui.shell_app import Shell

type ShellSlashCmdFunc = Callable[[Any, str], None | Awaitable[None]]


# ---------------------------------------------------------------------------
# SlashCommand + registry
# ---------------------------------------------------------------------------


class SlashCommand(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str
    description: str
    func: ShellSlashCmdFunc
    aliases: list[str] = Field(default_factory=list)

    def slash_name(self) -> str:
        return f"/{self.name}"


class SlashCommandRegistry:
    def __init__(self) -> None:
        self._commands: dict[str, SlashCommand] = {}

    def command(
            self,
            func: ShellSlashCmdFunc | None = None,
            *,
            name: str | None = None,
            aliases: list[str] | None = None,
            description: str = "",
    ) -> Any:
        """Decorator — can be used as @registry.command or @registry.command(aliases=[...])."""

        def _register(fn: ShellSlashCmdFunc) -> ShellSlashCmdFunc:
            fn_name = getattr(fn, "__name__", fn.__class__.__name__)
            raw_doc = getattr(fn, "__doc__", "") or ""
            doc_lines = raw_doc.strip().splitlines()
            cmd_name = name or fn_name
            cmd_desc = description or (doc_lines[0] if doc_lines else "")
            cmd = SlashCommand(
                name=cmd_name,
                description=cmd_desc,
                func=fn,
                aliases=aliases or [],
            )
            self._commands[cmd_name] = cmd
            for alias in cmd.aliases:
                self._commands[alias] = cmd
            return fn

        if func is not None:
            return _register(func)
        return _register

    def find_command(self, name: str) -> SlashCommand | None:
        return self._commands.get(name)

    def list_commands(self) -> list[SlashCommand]:
        seen: set[str] = set()
        result: list[SlashCommand] = []
        for cmd in self._commands.values():
            if cmd.name not in seen:
                seen.add(cmd.name)
                result.append(cmd)
        return sorted(result, key=lambda c: c.name)


# ---------------------------------------------------------------------------
# 全局注册表
# ---------------------------------------------------------------------------

registry = SlashCommandRegistry()  # agent mode
shell_mode_registry = SlashCommandRegistry()  # shell mode


class ShellExit(Exception):
    pass


_PROVIDER_PANEL_TEXT_KEY_EVENTS: dict[KeyEvent, str] = {
    KeyEvent.NUM_1: "1",
    KeyEvent.NUM_2: "2",
    KeyEvent.NUM_3: "3",
    KeyEvent.NUM_4: "4",
    KeyEvent.NUM_5: "5",
}


def _provider_panel_event_text(event: KeyInput) -> str | None:
    if isinstance(event, str) and len(event) == 1 and event.isprintable():
        return event
    if isinstance(event, KeyEvent):
        return _PROVIDER_PANEL_TEXT_KEY_EVENTS.get(event)
    return None


def parse_slash_command_call(
        text: str,
        *,
        known_command_names: Iterable[str] | None = None,
) -> tuple[str, str] | None:
    """Return (name, args) if text is a slash command, else None."""
    invocation = SlashCommandParser.parse(text, known_command_names=known_command_names)
    if invocation is None:
        return None
    return invocation.name, invocation.arguments


@dataclass(frozen=True)
class _ModelChoice:
    provider_id: str
    model_id: str
    description: str = ""

    @property
    def label(self) -> str:
        return f"{self.provider_id}/{self.model_id}"


@dataclass(frozen=True)
class _SessionChoice:
    session_id: str
    title: str
    updated_at_ms: int
    message_count: int


@dataclass(frozen=True)
class RewindChoice:
    message_id: str | None
    preview: str
    input_text: str
    created_at_ms: int
    current: bool = False
    additions: int = 0
    deletions: int = 0
    diffs: tuple[FileDiff, ...] = ()
    summary_available: bool = False


RewindMode = Literal["conversation", "both"]


@dataclass(frozen=True)
class RewindRequest:
    choice: RewindChoice
    mode: RewindMode | None


def _reload_model_card_manager() -> ModelCardManager:
    model_card_manager.reload_from_shared_config()
    return model_card_manager


def _parse_provider_args(raw: str) -> list[str]:
    tokens = shlex.split(raw)
    flags = [token for token in tokens if token.startswith("--")]
    if flags:
        raise ValueError("/provider is user-scoped; scope flags are not supported")
    return tokens


def _provider_usage() -> str:
    return (
        "Usage: /provider\n"
        "  /provider\n"
        "  /provider list\n"
        "  /provider fetch <provider>\n"
        "  /provider add <provider> <model>\n"
        "  /provider remove <provider> <model>\n"
        "  /provider clear <provider>\n"
        "  /provider enable <provider>\n"
        "  /provider disable <provider>\n"
        "  /provider create <provider> [api_format] [api_base]\n"
        "  /provider delete <provider>\n"
        "  /provider set <provider> <field> <value>"
    )


def _collect_enabled_model_choices(mgr: ModelCardManager) -> list[_ModelChoice]:
    return [
        _ModelChoice(
            provider_id=model.provider_id or "",
            model_id=model.id,
            description=model.description or "",
        )
        for model in mgr.get_all_models(kind="chat")
        if model.provider_id
    ]


class _ModelSelector:
    def __init__(
            self,
            choices: list[_ModelChoice],
            current_provider: str,
            current_model: str,
    ) -> None:
        self._choices = choices
        self._current_provider = current_provider
        self._current_model = current_model
        self._search = PanelSearchState()
        self._focus = 0
        self._window_size = 14
        self._focus_current_model()

    @property
    def is_search_active(self) -> bool:
        return self._search.active

    def start_search(self) -> None:
        self._search.activate()

    def clear_search(self) -> bool:
        if self._search.has_query:
            self._search.clear()
            self._focus_current_model()
            return True
        if self._search.active:
            self._search.deactivate()
            return True
        return False

    def search_input(self, char: str) -> None:
        focused = self.current()
        self._search.activate()
        self._search.input(char)
        self._restore_focus(focused)

    def search_backspace(self) -> None:
        focused = self.current()
        if self._search.query:
            self._search.backspace()
            self._restore_focus(focused)
            return
        self._search.deactivate()

    def move(self, delta: int) -> None:
        visible = self._visible_choices()
        if not visible:
            self._focus = 0
            return
        self._focus = max(0, min(len(visible) - 1, self._focus + delta))

    def current(self) -> _ModelChoice | None:
        visible = self._visible_choices()
        if not visible:
            return None
        return visible[self._focus]

    def render(self) -> RenderableType:
        total = len(self._choices)
        if total == 0:
            return Panel(Text("No enabled models found", style="yellow"))

        visible = self._visible_choices()
        visible_total = len(visible)
        window = min(self._window_size, max(visible_total, 1))
        start = max(0, min(self._focus - window // 2, max(visible_total - window, 0)))
        end = min(visible_total, start + window)

        search_content, is_placeholder = PanelSearchRenderer.search_content(
            self._search,
            placeholder="models",
        )
        search_text = Text()
        search_text.append("⌕ ", style="grey50")
        search_text.append(search_content, style="grey62" if is_placeholder else "white")

        lines: list[RenderableType] = [
            Panel(
                search_text,
                border_style="grey35",
                padding=(0, 1),
                box=box.ROUNDED,
            ),
            Text(PanelSearchRenderer.instruction_text(self._search), style="grey50"),
            Text(""),
            Text("Choose model", style="bold white"),
            Text(
                f"{visible_total} shown · {total} enabled chat models",
                style="grey60",
            ),
            Text(""),
        ]

        for idx in range(start, end):
            item = visible[idx]
            focused = idx == self._focus
            is_current = (
                    item.provider_id == self._current_provider
                    and item.model_id == self._current_model
            )

            line = Text()
            line.append("❯ " if focused else "  ", style="cyan" if focused else "grey50")
            line.append("● " if is_current else "  ", style="green" if is_current else "grey60")
            line_style = "bold cyan" if focused else ("green" if is_current else "white")
            line.append(item.label, style=line_style)
            lines.append(line)

        if visible_total == 0:
            lines.append(Text("No matching models", style="yellow"))
        elif visible_total > window:
            lines.append(Text(""))
            lines.append(Text(f"Showing {start + 1}-{end} / {visible_total}", style="grey50"))

        focused_item = self.current()
        if focused_item and focused_item.description:
            lines.append(Text(""))
            lines.append(Text("Description:", style="grey60"))
            lines.append(Text(focused_item.description, style="grey70"))

        return Panel(
            Group(*lines),
            title="[cyan bold]Model Selector[/cyan bold]",
            subtitle=f"Current: {self._current_provider}/{self._current_model}",
            border_style="cyan",
            padding=(0, 1),
        )

    def _visible_choices(self) -> list[_ModelChoice]:
        return [
            item
            for item in self._choices
            if self._search.matches(item.provider_id, item.model_id, item.description)
        ]

    def _focus_current_model(self) -> None:
        visible = self._visible_choices()
        for idx, item in enumerate(visible):
            if item.provider_id == self._current_provider and item.model_id == self._current_model:
                self._focus = idx
                return
        self._focus = 0

    def _restore_focus(self, focused: _ModelChoice | None) -> None:
        visible = self._visible_choices()
        if not visible:
            self._focus = 0
            return
        if focused is not None:
            for idx, item in enumerate(visible):
                if item.provider_id == focused.provider_id and item.model_id == focused.model_id:
                    self._focus = idx
                    return
        self._focus = 0


@asynccontextmanager
async def _keyboard_listener() -> Any:
    listener = KeyboardListener()
    await listener.start()
    try:
        yield listener
    finally:
        await listener.stop()


def _handle_btw_panel_key(panel: "BtwPanel", event: KeyEvent | str) -> Literal["noop", "refresh", "dismiss", "cancel"]:
    if panel.is_answered:
        if event == KeyEvent.UP:
            return "refresh" if panel.scroll_up() else "noop"
        if event == KeyEvent.DOWN:
            return "refresh" if panel.scroll_down(viewport_height=panel.last_viewport_height) else "noop"
        if event in (KeyEvent.SPACE, KeyEvent.ENTER, KeyEvent.ESCAPE):
            panel.handle_dismiss()
            return "dismiss"
        return "noop"

    if event == KeyEvent.ESCAPE:
        return "cancel"
    return "noop"


async def _run_btw_panel(panel: "BtwPanel", request: Coroutine[Any, Any, Any]) -> None:
    refresh_rate = 12
    frame_delay = 1 / refresh_rate
    result_task: asyncio.Task[Any] | None = asyncio.create_task(request)
    key_task: asyncio.Task[Any] | None = None

    try:
        with Live(
                panel.render(),
                console=console,
                refresh_per_second=refresh_rate,
                transient=True,
                vertical_overflow="crop",
        ) as live:
            async with _keyboard_listener() as listener:
                key_task = asyncio.create_task(listener.get())
                while True:
                    wait_set: set[asyncio.Task[Any]] = set()
                    if result_task is not None:
                        wait_set.add(result_task)
                    if key_task is not None:
                        wait_set.add(key_task)

                    done: set[asyncio.Task[Any]] = set()
                    if wait_set:
                        done, _pending = await asyncio.wait(
                            wait_set,
                            timeout=frame_delay,
                            return_when=asyncio.FIRST_COMPLETED,
                        )

                    should_refresh = False

                    if result_task is not None and result_task in done:
                        result = result_task.result()
                        if result.answer:
                            panel.finish(result.answer)
                        else:
                            panel.finish_error(result.error or "Failed to get answer.")
                        result_task = None
                        should_refresh = True

                    if key_task is not None and key_task in done:
                        event = key_task.result()
                        action = _handle_btw_panel_key(panel, event)
                        key_task = asyncio.create_task(listener.get())

                        if action == "cancel":
                            if result_task is not None and not result_task.done():
                                result_task.cancel()
                                with suppress(asyncio.CancelledError):
                                    await result_task
                            return
                        if action == "dismiss":
                            return
                        if action == "refresh":
                            should_refresh = True

                    if should_refresh or panel.is_answering:
                        live.update(panel.render(), refresh=True)
    finally:
        if key_task is not None and not key_task.done():
            key_task.cancel()
            with suppress(asyncio.CancelledError):
                await key_task
        if result_task is not None and not result_task.done():
            result_task.cancel()
            with suppress(asyncio.CancelledError):
                await result_task


def _panel_dimensions() -> tuple[int, int]:
    size = shutil.get_terminal_size((120, 40))
    width = max(size.columns - 2, 40)
    height = max(size.lines - 4, 10)
    return width, height


def _formatted_text_to_renderable(value: FormattedText) -> RenderableType:
    def _rich_style(style: str) -> str:
        tokens: list[str] = []
        for token in (style or "").split():
            if token.startswith("fg:"):
                tokens.append(token[3:])
            elif token.startswith("bg:"):
                tokens.append(f"on {token[3:]}")
            elif token == "noreverse":
                continue
            else:
                tokens.append(token)
        return " ".join(tokens)

    lines: list[Text] = [Text()]
    for style, fragment, *_ in value:
        parts = str(fragment).split("\n")
        rich_style = _rich_style(style)
        for index, part in enumerate(parts):
            if part:
                lines[-1].append(part, style=rich_style)
            if index != len(parts) - 1:
                lines.append(Text())
    if len(lines) == 1:
        return lines[0]
    return Group(*lines)


async def _run_config_panel(app: "Shell") -> None:
    controller = ConfigPanelController()
    toast_text = ""

    panel = ConfigPanel(controller, notify=lambda _message: None)
    controller.open()
    panel.open()

    with Live(
        console=console,
        refresh_per_second=15,
        transient=True,
        vertical_overflow="crop",
    ) as live:
        async with _keyboard_listener() as listener:
            width, height = _panel_dimensions()
            live.update(
                _formatted_text_to_renderable(panel.render(width=width, height=height, toast_text=toast_text)),
                refresh=True,
            )
            while controller.is_open:
                event = await listener.get()

                if panel.is_search_active:
                    if event == KeyEvent.ESCAPE:
                        panel.clear_search()
                    elif event == KeyEvent.BACKSPACE:
                        panel.search_backspace()
                    elif event == KeyEvent.SPACE:
                        panel.search_input(" ")
                    elif event in (KeyEvent.ENTER, KeyEvent.DOWN):
                        panel.accept_search_selection()
                    elif isinstance(event, str) and len(event) == 1 and event.isprintable():
                        panel.search_input(event)
                    width, height = _panel_dimensions()
                    live.update(
                        _formatted_text_to_renderable(panel.render(width=width, height=height, toast_text=toast_text)),
                        refresh=True,
                    )
                    continue

                if event == KeyEvent.CTRL_S:
                    panel.save(close_after_save=False)
                    sync_runtime = getattr(app, "_sync_session_runtime_preferences", None)
                    if callable(sync_runtime):
                        await sync_runtime(getattr(app, "_session_id", None))
                    if not controller.is_open:
                        return
                elif event == KeyEvent.ESCAPE:
                    if panel.in_detail:
                        panel.go_back()
                    else:
                        panel.close()
                        return
                elif event == KeyEvent.BACKSPACE:
                    if panel.view == "language":
                        panel.language_backspace()
                elif event == KeyEvent.SPACE:
                    if panel.view == "language":
                        panel.language_input(" ")
                    else:
                        panel.activate()
                elif event in (KeyEvent.ENTER, KeyEvent.TAB):
                    if panel.view == "language":
                        panel.language_confirm()
                    elif panel.view == "model":
                        panel.model_confirm()
                    else:
                        panel.activate()
                elif event == KeyEvent.UP or (isinstance(event, str) and event.lower() == "k"):
                    panel.move(-1)
                elif event == KeyEvent.DOWN or (isinstance(event, str) and event.lower() == "j"):
                    panel.move(1)
                elif isinstance(event, str):
                    if event == "/" and panel.is_searchable and not panel.is_search_active:
                        panel.start_search()
                    elif panel.view == "language" and len(event) == 1 and event.isprintable():
                        panel.language_input(event)

                width, height = _panel_dimensions()
                live.update(
                    _formatted_text_to_renderable(panel.render(width=width, height=height, toast_text=toast_text)),
                    refresh=True,
                )


async def _run_provider_panel(app: "Shell") -> None:
    controller = ProviderPanelController()
    toast_text = ""
    refresh_requested = False

    def _notify(_message: str) -> None:
        nonlocal refresh_requested
        refresh_requested = True

    def _request_refresh() -> None:
        nonlocal refresh_requested
        refresh_requested = True

    panel = ProviderPanel(
        controller,
        notify=_notify,
        request_refresh=_request_refresh,
    )
    panel.open()
    await panel.refresh()

    with Live(
        console=console,
        refresh_per_second=15,
        transient=True,
        vertical_overflow="crop",
    ) as live:
        async with _keyboard_listener() as listener:
            key_task: asyncio.Task[KeyInput] | None = asyncio.create_task(listener.get())
            width, height = _panel_dimensions()
            live.update(
                _formatted_text_to_renderable(panel.render(width=width, height=height, toast_text=toast_text)),
                refresh=True,
            )
            try:
                while controller.is_open:
                    done, _pending = await asyncio.wait(
                        {key_task},
                        timeout=0.08,
                        return_when=asyncio.FIRST_COMPLETED,
                    )

                    if refresh_requested:
                        refresh_requested = False
                        width, height = _panel_dimensions()
                        live.update(
                            _formatted_text_to_renderable(panel.render(width=width, height=height, toast_text=toast_text)),
                            refresh=True,
                        )

                    if key_task not in done:
                        continue

                    event = key_task.result()
                    key_task = asyncio.create_task(listener.get())

                    if panel.is_search_active:
                        if event == KeyEvent.ESCAPE:
                            panel.clear_search()
                        elif event == KeyEvent.BACKSPACE:
                            panel.search_backspace()
                        elif event == KeyEvent.SPACE:
                            panel.search_input(" ")
                        elif event in (KeyEvent.ENTER, KeyEvent.DOWN):
                            panel.accept_search_selection()
                        elif (text_event := _provider_panel_event_text(event)) is not None:
                            panel.search_input(text_event)
                        width, height = _panel_dimensions()
                        live.update(
                            _formatted_text_to_renderable(panel.render(width=width, height=height, toast_text=toast_text)),
                            refresh=True,
                        )
                        continue

                    if event == KeyEvent.CTRL_S:
                        await panel.save()
                        sync_runtime = getattr(app, "_sync_session_runtime_preferences", None)
                        if callable(sync_runtime):
                            await sync_runtime(getattr(app, "_session_id", None))
                    elif event == KeyEvent.CTRL_V:
                        pasted_text = read_clipboard_text() or ""
                        if panel.is_provider_edit_open:
                            panel.provider_edit_paste(pasted_text)
                        elif panel.is_custom_provider_open:
                            panel.custom_provider_paste(pasted_text)
                    elif event == KeyEvent.CTRL_Y:
                        if panel.is_provider_edit_open or panel.is_custom_provider_open:
                            panel.toggle_api_key_reveal()
                    elif event == KeyEvent.ESCAPE:
                        if panel.in_detail:
                            panel.go_back()
                        else:
                            panel.close()
                            return
                    elif event == KeyEvent.BACKSPACE:
                        if panel.is_provider_edit_open:
                            panel.provider_edit_backspace()
                        elif panel.is_custom_provider_open:
                            panel.custom_provider_backspace()
                        elif panel.in_detail:
                            panel.go_back()
                    elif event == KeyEvent.SPACE:
                        if panel.is_provider_edit_open:
                            panel.provider_edit_space()
                        elif panel.is_custom_provider_open:
                            panel.custom_provider_space()
                        elif panel.is_model_features_open:
                            await panel.activate_selected()
                    elif event == KeyEvent.ENTER:
                        await panel.activate_selected()
                    elif event == KeyEvent.TAB:
                        if panel.is_provider_edit_open or panel.is_custom_provider_open:
                            pass
                        else:
                            panel.move(1)
                    elif event == KeyEvent.UP or (isinstance(event, str) and event.lower() == "k"):
                        panel.move(-1)
                    elif event == KeyEvent.DOWN or (isinstance(event, str) and event.lower() == "j"):
                        panel.move(1)
                    elif (text_event := _provider_panel_event_text(event)) is not None:
                        if text_event == "/" and panel.is_searchable and not panel.is_search_active:
                            panel.start_search()
                        elif panel.is_provider_edit_open:
                            panel.provider_edit_input(text_event)
                        elif panel.is_custom_provider_open:
                            panel.custom_provider_input(text_event)

                    width, height = _panel_dimensions()
                    live.update(
                        _formatted_text_to_renderable(panel.render(width=width, height=height, toast_text=toast_text)),
                        refresh=True,
                    )
            finally:
                if key_task is not None and not key_task.done():
                    key_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await key_task


async def _run_mcp_panel(app: "Shell") -> None:
    controller = McpPanelController()
    toast_text = ""
    refresh_requested = False

    def _notify(_message: str) -> None:
        nonlocal refresh_requested
        refresh_requested = True

    panel = McpPanel(controller, notify=_notify)
    panel.open()
    await panel.refresh()

    with Live(
        console=console,
        refresh_per_second=15,
        transient=True,
        vertical_overflow="crop",
    ) as live:
        async with _keyboard_listener() as listener:
            key_task: asyncio.Task[KeyInput] | None = asyncio.create_task(listener.get())
            width, height = _panel_dimensions()
            live.update(
                _formatted_text_to_renderable(panel.render(width=width, height=height, toast_text=toast_text)),
                refresh=True,
            )
            try:
                while controller.is_open:
                    done, _pending = await asyncio.wait(
                        {key_task},
                        timeout=0.08,
                        return_when=asyncio.FIRST_COMPLETED,
                    )

                    if refresh_requested:
                        refresh_requested = False
                        width, height = _panel_dimensions()
                        live.update(
                            _formatted_text_to_renderable(panel.render(width=width, height=height, toast_text=toast_text)),
                            refresh=True,
                        )

                    if key_task not in done:
                        continue

                    event = key_task.result()
                    key_task = asyncio.create_task(listener.get())

                    if panel.is_search_active:
                        if event == KeyEvent.ESCAPE:
                            panel.clear_search()
                        elif event == KeyEvent.BACKSPACE:
                            panel.search_backspace()
                        elif event == KeyEvent.SPACE:
                            panel.search_input(" ")
                        elif event in (KeyEvent.ENTER, KeyEvent.DOWN):
                            panel.accept_search_selection()
                        elif isinstance(event, str) and len(event) == 1 and event.isprintable():
                            panel.search_input(event)
                        width, height = _panel_dimensions()
                        live.update(
                            _formatted_text_to_renderable(panel.render(width=width, height=height, toast_text=toast_text)),
                            refresh=True,
                        )
                        continue

                    if event == KeyEvent.ESCAPE:
                        if panel.in_detail:
                            panel.go_back()
                        else:
                            panel.close()
                            return
                    elif event == KeyEvent.BACKSPACE:
                        if panel.in_detail:
                            panel.go_back()
                    elif event == KeyEvent.ENTER:
                        await panel.activate_selected()
                    elif event == KeyEvent.TAB:
                        panel.move(1)
                    elif event == KeyEvent.UP or (isinstance(event, str) and event.lower() == "k"):
                        panel.move(-1)
                    elif event == KeyEvent.DOWN or (isinstance(event, str) and event.lower() == "j"):
                        panel.move(1)
                    elif isinstance(event, str):
                        if event == "/" and panel.is_searchable and not panel.is_search_active:
                            panel.start_search()

                    width, height = _panel_dimensions()
                    live.update(
                        _formatted_text_to_renderable(panel.render(width=width, height=height, toast_text=toast_text)),
                        refresh=True,
                    )
            finally:
                if key_task is not None and not key_task.done():
                    key_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await key_task


async def _pick_model(
        choices: list[_ModelChoice],
        current_provider: str,
        current_model: str,
) -> _ModelChoice | None:
    selector = _ModelSelector(choices, current_provider, current_model)
    with Live(
            selector.render(),
            console=console,
            refresh_per_second=15,
            transient=True,
            vertical_overflow="crop",
    ) as live:
        async with _keyboard_listener() as listener:
            live.update(selector.render(), refresh=True)
            while True:
                event = await listener.get()
                if event == KeyEvent.UP:
                    selector.move(-1)
                elif event in (KeyEvent.DOWN, KeyEvent.TAB):
                    selector.move(1)
                elif event == KeyEvent.ENTER:
                    current = selector.current()
                    if current is not None:
                        return current
                elif event == KeyEvent.ESCAPE:
                    if selector.clear_search():
                        live.update(selector.render(), refresh=True)
                        continue
                    return None
                elif event == KeyEvent.BACKSPACE:
                    selector.search_backspace()
                elif event == KeyEvent.SPACE and selector.is_search_active:
                    selector.search_input(" ")
                elif isinstance(event, str):
                    if event == "/" and not selector.is_search_active:
                        selector.start_search()
                    elif selector.is_search_active:
                        selector.search_input(event)
                    # j/k support for vim-like navigation.
                    elif event.lower() == "j":
                        selector.move(1)
                    elif event.lower() == "k":
                        selector.move(-1)
                live.update(selector.render(), refresh=True)


def _format_ts(ms: int) -> str:
    if ms <= 0:
        return "-"
    dt = datetime.fromtimestamp(ms / 1000)
    return dt.strftime("%m-%d %H:%M")


async def _list_recent_sessions(limit: int = 30) -> list[_SessionChoice]:
    from sqlalchemy import desc, func, select

    from we0_agent.core.project.instance import Instance
    from we0_agent.core.storage.db import get_session
    from we0_agent.core.storage.schema import MessageRow, SessionRow

    project_id = Instance.project().id

    async for db in get_session():
        rows = (
            await db.execute(
                select(SessionRow)
                .where(col(SessionRow.project_id) == project_id)
                .where(col(SessionRow.time_archived).is_(None))
                .order_by(desc(col(SessionRow.time_updated)), desc(col(SessionRow.time_created)))
                .limit(limit)
            )
        ).scalars().all()

        if not rows:
            return []

        ids = [r.id for r in rows]
        count_rows = (
            await db.execute(
                select(col(MessageRow.session_id), func.count(col(MessageRow.id)))
                .where(col(MessageRow.session_id).in_(ids))
                .group_by(col(MessageRow.session_id))
            )
        ).all()
        count_map = {sid: int(cnt) for sid, cnt in count_rows}

        return [
            _SessionChoice(
                session_id=r.id,
                title=(r.title or "").strip() or "(untitled)",
                updated_at_ms=int(r.time_updated or r.time_created or 0),
                message_count=count_map.get(r.id, 0),
            )
            for r in rows
        ]

    return []


class _SessionSelector:
    def __init__(self, choices: list[_SessionChoice], current_session_id: str | None) -> None:
        self._choices = choices
        self._current_session_id = current_session_id
        self._focus = 0
        self._window_size = 12
        if current_session_id:
            for idx, item in enumerate(self._choices):
                if item.session_id == current_session_id:
                    self._focus = idx
                    break

    def move(self, delta: int) -> None:
        if not self._choices:
            self._focus = 0
            return
        self._focus = max(0, min(len(self._choices) - 1, self._focus + delta))

    def current(self) -> _SessionChoice:
        return self._choices[self._focus]

    def render(self) -> RenderableType:
        total = len(self._choices)
        if total == 0:
            return Panel(Text("No sessions found for this project", style="yellow"))

        window = min(self._window_size, total)
        start = max(0, min(self._focus - window // 2, total - window))
        end = min(total, start + window)

        lines: list[RenderableType] = [
            Text("Resume conversation", style="bold white"),
            Text("↑/↓ move · Enter confirm · Esc cancel", style="grey50"),
            Text(""),
        ]

        for idx in range(start, end):
            item = self._choices[idx]
            focused = idx == self._focus
            is_current = item.session_id == self._current_session_id

            head = Text()
            head.append("❯ " if focused else "  ", style="cyan" if focused else "grey50")
            head.append("● " if is_current else "  ", style="green" if is_current else "grey60")
            line_style = "bold cyan" if focused else ("green" if is_current else "white")
            head.append(item.session_id, style=line_style)
            lines.append(head)

            detail = Text()
            detail.append("    ")
            detail.append(item.title[:84], style="grey70")
            detail.append("  ·  ", style="grey50")
            detail.append(_format_ts(item.updated_at_ms), style="grey60")
            detail.append("  ·  ", style="grey50")
            detail.append(f"{item.message_count} msgs", style="grey60")
            lines.append(detail)

        if total > window:
            lines.append(Text(""))
            lines.append(Text(f"Showing {start + 1}-{end} / {total}", style="grey50"))

        return Panel(
            Group(*lines),
            title="[cyan bold]Resume Session[/cyan bold]",
            border_style="cyan",
            padding=(0, 1),
        )


async def _pick_session(
        choices: list[_SessionChoice],
        current_session_id: str | None,
) -> _SessionChoice | None:
    selector = _SessionSelector(choices, current_session_id)
    with Live(
            selector.render(),
            console=console,
            refresh_per_second=15,
            transient=True,
            vertical_overflow="crop",
    ) as live:
        async with _keyboard_listener() as listener:
            live.update(selector.render(), refresh=True)
            while True:
                event = await listener.get()
                if event == KeyEvent.UP:
                    selector.move(-1)
                elif event in (KeyEvent.DOWN, KeyEvent.TAB):
                    selector.move(1)
                elif event == KeyEvent.ENTER:
                    return selector.current()
                elif event == KeyEvent.ESCAPE:
                    return None
                elif isinstance(event, str):
                    if event.lower() == "j":
                        selector.move(1)
                    elif event.lower() == "k":
                        selector.move(-1)
                live.update(selector.render(), refresh=True)


def _normalize_preview_text(text: str, max_len: int = 180) -> str:
    one_line = " ".join(text.split())
    if len(one_line) <= max_len:
        return one_line
    return one_line[: max_len - 1] + "…"


def _message_input_text(message: Any) -> str:
    text = "\n".join(
        part.text.rstrip()
        for part in message.parts
        if isinstance(part, TextPart) and part.text and part.text.strip() and not part.synthetic
    ).strip()
    return text


def _message_text_preview(message: Any) -> str:
    text = _message_input_text(message)
    return _normalize_preview_text(text) if text else "(no text content)"


def _is_rewindable_user_message(message: MessageWithParts) -> bool:
    if not isinstance(message.info, UserMessage):
        return False
    return any(isinstance(part, TextPart) and not bool(part.synthetic) for part in message.parts)


def _messages_from_boundary(
        messages: list[MessageWithParts],
        message_id: str,
) -> list[MessageWithParts]:
    found = False
    selected: list[MessageWithParts] = []
    for msg in messages:
        if not found and msg.info.id == message_id:
            found = True
        if found:
            selected.append(msg)
    return selected


def _format_rewind_diff_summary(choice: RewindChoice) -> str:
    if not choice.diffs:
        return "No code changes"

    first = choice.diffs[0]
    name = Path(first.file).name or first.file
    summary = f"{name} +{first.additions} -{first.deletions}"
    if len(choice.diffs) == 1:
        return summary
    return f"{summary}  ·  +{len(choice.diffs) - 1} more"


def _build_rewind_choices(
        messages: list[MessageWithParts],
) -> list[RewindChoice]:
    rewind_messages: list[RewindChoice] = []
    for msg in messages:
        if not _is_rewindable_user_message(msg):
            continue
        summary = msg.info.summary if isinstance(msg.info, UserMessage) else None
        diffs = tuple(summary.diffs) if summary is not None else ()
        rewind_messages.append(
            RewindChoice(
                message_id=msg.info.id,
                preview=_message_text_preview(msg),
                input_text=_message_input_text(msg),
                created_at_ms=int(msg.info.time.created or 0),
                additions=sum(item.additions for item in diffs),
                deletions=sum(item.deletions for item in diffs),
                diffs=diffs,
                summary_available=summary is not None,
            )
        )
    rewind_messages.append(
        RewindChoice(
            message_id=None,
            preview="(current)",
            input_text="",
            created_at_ms=0,
            current=True,
        )
    )
    return rewind_messages


async def list_rewind_choices(
        session_id: str,
        *,
        hydrate_summaries: bool = True,
        message_ids: Iterable[str] | None = None,
) -> tuple[list[RewindChoice], str | None]:
    _ = hydrate_summaries
    _ = message_ids
    row = await Session.get(session_id)
    if row is None:
        return [], None

    info = Session.from_row(row)
    messages = await Session.stream_messages(session_id)
    choices = _build_rewind_choices(messages)
    return choices, info.revert.message_id if info.revert else None


class _RewindSelector:
    def __init__(self, choices: list[RewindChoice], current_message_id: str | None) -> None:
        self._choices = choices
        self._focus = 0
        self._window_size = 6
        latest_choice_index = next(
            (idx for idx in range(len(self._choices) - 1, -1, -1) if not self._choices[idx].current),
            0,
        )
        self._focus = latest_choice_index
        if current_message_id:
            for idx, item in enumerate(self._choices):
                if item.message_id == current_message_id:
                    self._focus = idx
                    break

    def move(self, delta: int) -> None:
        if not self._choices:
            self._focus = 0
            return
        count = len(self._choices)
        self._focus = (self._focus + delta) % count

    def current(self) -> RewindChoice:
        return self._choices[self._focus]

    def render(self) -> RenderableType:
        total = len(self._choices)
        if total == 0:
            return Panel(Text("No user messages available to rewind", style="yellow"))

        window = min(self._window_size, total)
        start = max(0, min(self._focus - window // 2, total - window))
        end = min(total, start + window)

        lines: list[RenderableType] = [
            Text("Restore the code and/or conversation to the point before…", style="grey70"),
            Text("↑/↓ move · Enter confirm · Esc cancel", style="grey50"),
            Text(""),
        ]

        for idx in range(start, end):
            item = self._choices[idx]
            focused = idx == self._focus
            prefix_style = "bold cyan" if focused else "grey50"
            line_style = "bold cyan" if focused else ("italic cyan" if item.current else "white")

            line = Text()
            line.append("❯ " if focused else "  ", style=prefix_style)
            line.append(item.preview, style=line_style)
            lines.append(line)

            detail = Text()
            detail.append("    ")
            if item.current:
                detail.append("Current session state", style="grey60")
            elif item.summary_available:
                detail.append(_format_rewind_diff_summary(item), style="grey60")
            lines.append(detail)
            if idx != end - 1:
                lines.append(Text(""))

        if total > window:
            lines.append(Text(""))
            lines.append(Text(f"Showing {start + 1}-{end} / {total}", style="grey50"))

        return Panel(
            Group(*lines),
            title="[blue bold]Rewind[/blue bold]",
            border_style="blue",
            padding=(0, 1),
        )


async def _pick_rewind_choice(
        choices: list[RewindChoice],
        *,
        current_message_id: str | None,
) -> RewindChoice | None:
    selector = _RewindSelector(choices, current_message_id)
    with Live(
            selector.render(),
            console=console,
            refresh_per_second=15,
            transient=True,
            vertical_overflow="crop",
    ) as live:
        async with _keyboard_listener() as listener:
            live.update(selector.render(), refresh=True)
            while True:
                event = await listener.get()
                if event == KeyEvent.UP:
                    selector.move(-1)
                elif event in (KeyEvent.DOWN, KeyEvent.TAB):
                    selector.move(1)
                elif event == KeyEvent.ENTER:
                    return selector.current()
                elif event == KeyEvent.ESCAPE:
                    return None
                elif isinstance(event, str):
                    if event.lower() == "j":
                        selector.move(1)
                    elif event.lower() == "k":
                        selector.move(-1)
                live.update(selector.render(), refresh=True)


@dataclass(frozen=True)
class _RewindModeChoice:
    mode: RewindMode | None
    label: str


class _RewindModeSelector:
    def __init__(self, choice: RewindChoice) -> None:
        self._choice = choice
        self._focus = 0
        self._options = [
            _RewindModeChoice(mode="both", label="Restore code and conversation"),
            _RewindModeChoice(mode="conversation", label="Restore conversation"),
            _RewindModeChoice(mode=None, label="Never mind"),
        ]

    def move(self, delta: int) -> None:
        total = len(self._options)
        self._focus = (self._focus + delta) % total

    def current(self) -> _RewindModeChoice:
        return self._options[self._focus]

    def render(self) -> RenderableType:
        body: list[RenderableType] = [
            Text("Confirm you want to restore to the point before you sent this message:", style="grey70"),
            Text(""),
            Text(f"  {self._choice.preview}", style="bold white"),
        ]

        if self._choice.created_at_ms:
            body.append(Text(f"  ({_format_ts(self._choice.created_at_ms)})", style="grey60"))

        body.extend([
            Text(""),
            Text("The conversation will be forked.", style="grey70"),
        ])

        if self._choice.summary_available and self._choice.diffs:
            body.append(
                Text(
                    f"The code will be restored +{self._choice.additions} -{self._choice.deletions} in "
                    f"{', '.join(Path(item.file).name or item.file for item in self._choice.diffs[:2])}"
                    + (" …" if len(self._choice.diffs) > 2 else ""),
                    style="grey70",
                )
            )
        elif self._choice.summary_available:
            body.append(Text("No recorded code changes for this rewind point.", style="grey70"))

        body.append(Text(""))

        for idx, option in enumerate(self._options, start=1):
            focused = idx - 1 == self._focus
            line = Text()
            line.append("❯ " if focused else "  ", style="bold cyan" if focused else "grey50")
            line.append(f"{idx}. ", style="bold white" if focused else "grey70")
            line.append(option.label, style="bold cyan" if focused else "white")
            body.append(line)

        body.extend([
            Text(""),
            Text("Rewinding does not affect files edited manually or via bash.", style="yellow"),
        ])

        return Panel(
            Group(*body),
            title="[blue bold]Rewind[/blue bold]",
            border_style="blue",
            padding=(0, 1),
        )


async def _pick_rewind_mode(choice: RewindChoice) -> RewindMode | None:
    selector = _RewindModeSelector(choice)
    with Live(
            selector.render(),
            console=console,
            refresh_per_second=15,
            transient=True,
            vertical_overflow="crop",
    ) as live:
        async with _keyboard_listener() as listener:
            live.update(selector.render(), refresh=True)
            while True:
                event = await listener.get()
                if event == KeyEvent.UP:
                    selector.move(-1)
                elif event in (KeyEvent.DOWN, KeyEvent.TAB):
                    selector.move(1)
                elif event == KeyEvent.ENTER:
                    return selector.current().mode
                elif event == KeyEvent.ESCAPE:
                    return None
                elif isinstance(event, str):
                    if event == "1":
                        return "both"
                    if event == "2":
                        return "conversation"
                    if event == "3":
                        return None
                    if event.lower() == "j":
                        selector.move(1)
                    elif event.lower() == "k":
                        selector.move(-1)
                live.update(selector.render(), refresh=True)


async def pick_rewind_request(session_id: str) -> RewindRequest | None:
    choices, current_message_id = await list_rewind_choices(session_id)
    if not any(not item.current for item in choices):
        return None
    choice = await _pick_rewind_choice(choices, current_message_id=current_message_id)
    if choice is None:
        return None
    if choice.current:
        return RewindRequest(choice=choice, mode=None)
    mode = await _pick_rewind_mode(choice)
    if mode is None:
        return None
    return RewindRequest(choice=choice, mode=mode)


async def apply_rewind_request(session_id: str, request: RewindRequest) -> SessionInfo | None:
    choice = request.choice
    if choice.current:
        return await SessionRevert.unrevert(session_id=session_id)
    if choice.message_id is None:
        return None
    return await SessionRevert.revert(
        session_id=session_id,
        message_id=choice.message_id,
        mode=request.mode or "both",
    )


async def _print_session_history_preview(session_id: str, *, limit_messages: int = 8) -> None:
    from we0_agent.core.session.message import AssistantMessage, UserMessage

    msgs = await Session.stream_messages(session_id)
    if not msgs:
        console.print("[grey50]No history in this session yet[/grey50]")
        return

    tail = msgs[-limit_messages:]
    lines: list[RenderableType] = [Text("Recent context:", style="bold cyan")]
    shown = 0
    for mwp in tail:
        text_parts = [
            p.text.strip()
            for p in mwp.parts
            if isinstance(p, TextPart) and p.text and p.text.strip()
        ]
        if not text_parts:
            continue
        preview = _normalize_preview_text("\n".join(text_parts))
        if isinstance(mwp.info, UserMessage):
            prefix = "You"
            style = "bold white"
        elif isinstance(mwp.info, AssistantMessage):
            prefix = "Assistant"
            style = "green"
        else:
            prefix = "Message"
            style = "white"
        line = Text()
        line.append("  ")
        line.append(f"{prefix}: ", style=style)
        line.append(preview, style="grey70")
        lines.append(line)
        shown += 1

    if shown == 0:
        console.print("[grey50]Session resumed, but no text messages to preview[/grey50]")
        return

    console.print(Group(*lines))


_KEYBOARD_SHORTCUTS = [
    ("Ctrl-G", "Switch between agent and shell mode"),
    ("Shift-Tab", "Cycle default, accept-edits, and plan"),
    ("Esc Esc", "Open rewind selector"),
    ("Tab", "Complete slash commands"),
    ("Ctrl-X", "Activate @file line selector (#L...)"),
    ("Ctrl-J / Alt-Enter", "Insert newline"),
    ("Ctrl-C", "Clear input; press again to exit"),
    ("Ctrl-D", "Exit"),
]

from we0_agent.common.constants.constants import Constants as _C
from we0_agent.core.session.prompt_registry import prompts as _prompts

_INIT_PROJECT_PROMPT = _prompts.get(_C.PromptKeys.SLASH_INIT_PROJECT)


@registry.command
async def btw(app: "Shell", args: str) -> None:
    """Ask a quick side question using current conversation context"""
    question = args.strip()
    if not question:
        console.print("[grey50]Usage: /btw <question>[/grey50]")
        return

    session_id = getattr(app, "_session_id", None)
    if not session_id:
        console.print("[grey50]No active session[/grey50]")
        return

    from we0_agent.core.session.btw import ask_btw
    from we0_agent.core.session.session import Session
    from we0_agent.ui.btw_panel import BtwPanel

    history = await Session.stream_messages(session_id)
    panel = BtwPanel(question)
    await _run_btw_panel(panel, ask_btw(question, session_id, history))


@registry.command(aliases=["quit"])
@shell_mode_registry.command(aliases=["quit"])
def exit(app: "Shell", args: str) -> None:  # noqa: A001
    """Exit the application"""
    raise ShellExit()


@registry.command
@shell_mode_registry.command
async def new(app: "Shell", args: str) -> None:
    """Start a new session"""
    if args.strip():
        console.print("[grey50]/new does not take arguments[/grey50]")

    row = await Session.create()
    app._session_id = row.id
    sync_tokens = getattr(app, "sync_session_context_tokens", None)
    if callable(sync_tokens):
        await sync_tokens(row.id)
    reset_terminal_view()
    print_welcome_card(name=getattr(app, "name", "we0"), session_id=row.id)


@registry.command
@shell_mode_registry.command
async def model(app: "Shell", args: str) -> None:
    """Open model selector"""
    if args.strip():
        console.print("[grey50]/model does not take args; opening selector...[/grey50]")

    session_id, _ = await app._ensure_session()

    try:
        mgr = _reload_model_card_manager()
    except Exception as e:
        console.print(f"[red]Failed to load model config: {e}[/red]")
        return

    choices = _collect_enabled_model_choices(mgr)
    if not choices:
        console.print("[yellow]No enabled models available in ~/.we0claw/config.json[/yellow]")
        return

    current_model = await Session.get_last_model(session_id)
    selected = await _pick_model(
        choices=choices,
        current_provider=current_model.provider_id,
        current_model=current_model.model_id,
    )
    if selected is None:
        console.print("[grey50]Model switch canceled[/grey50]")
        return

    try:
        from we0_agent.ui.prompt import set_current_model_label
        set_current_model_label(f"{selected.provider_id}/{selected.model_id}")
    except Exception:
        pass
    try:
        await Session.set_model(
            session_id,
            MessageModel(provider_id=selected.provider_id, model_id=selected.model_id),
        )
        await app._sync_session_runtime_preferences(session_id)
    except Exception as e:
        console.print(f"[yellow]Failed to persist the project model setting: {e}[/yellow]")
    console.print(
        f"[green]Switched model to[/green] [bold]{selected.provider_id}/{selected.model_id}[/bold]"
    )


@registry.command
@shell_mode_registry.command
def tasks(app: "Shell", args: str) -> None:
    """Show background tasks"""
    if args.strip():
        console.print("[grey50]/tasks does not take arguments[/grey50]")
    app.open_tasks_panel()


@registry.command
async def mcp(app: "Shell", args: str) -> None:
    """Manage MCP servers"""
    raw = args.strip()
    if raw:
        from we0_agent.ui.mcp_panel import McpPanelActions

        parts = raw.split(None, 1)
        verb = parts[0].lower()
        server_name = parts[1].strip() if len(parts) > 1 else ""
        if verb == "enable" and server_name:
            try:
                console.print(f"[green]{await McpPanelActions.set_enabled(server_name, True)}[/green]")
            except ValueError as e:
                console.print(f"[red]{e}[/red]")
            return
        if verb == "disable" and server_name:
            try:
                console.print(f"[green]{await McpPanelActions.set_enabled(server_name, False)}[/green]")
            except ValueError as e:
                console.print(f"[red]{e}[/red]")
            return
        console.print("[grey50]Usage: /mcp [enable|disable <server-name>][/grey50]")
        return
    await _run_mcp_panel(app)


@registry.command
async def provider(app: "Shell", args: str) -> None:
    """Manage providers"""
    raw = args.strip()
    if not raw:
        await _run_provider_panel(app)
        return

    try:
        tokens = _parse_provider_args(raw)
    except ValueError as e:
        console.print(f"[red]{e}[/red]")
        return

    if not tokens:
        console.print(f"[grey50]{_provider_usage()}[/grey50]")
        return

    verb = tokens[0].lower()

    try:
        if verb == "list" and len(tokens) == 1:
            console.print(ProviderConfigService.format_summary(scope="user"))
            return

        if verb == "fetch" and len(tokens) == 2:
            result = ProviderConfigService.fetch_models(
                tokens[1],
                scope="user",
            )
            _reload_model_card_manager()
            console.print(f"[green]{result.message}[/green]")
            return

        if verb == "add" and len(tokens) == 3:
            result = ProviderConfigService.add_model(
                tokens[1],
                tokens[2],
                scope="user",
            )
            _reload_model_card_manager()
            console.print(f"[green]{result.message}[/green]")
            return

        if verb in {"remove", "rm"} and len(tokens) == 3:
            result = ProviderConfigService.remove_model(
                tokens[1],
                tokens[2],
                scope="user",
            )
            _reload_model_card_manager()
            console.print(f"[green]{result.message}[/green]")
            return

        if verb == "clear" and len(tokens) == 2:
            result = ProviderConfigService.clear_models(
                tokens[1],
                scope="user",
            )
            _reload_model_card_manager()
            console.print(f"[green]{result.message}[/green]")
            return

        if verb == "enable" and len(tokens) == 2:
            result = ProviderConfigService.set_enabled(
                tokens[1],
                True,
                scope="user",
            )
            _reload_model_card_manager()
            console.print(f"[green]{result.message}[/green]")
            return

        if verb == "disable" and len(tokens) == 2:
            result = ProviderConfigService.set_enabled(
                tokens[1],
                False,
                scope="user",
            )
            _reload_model_card_manager()
            console.print(f"[green]{result.message}[/green]")
            return

        if verb == "create" and 2 <= len(tokens) <= 4:
            api_format = tokens[2] if len(tokens) >= 3 else None
            api_base = tokens[3] if len(tokens) >= 4 else None
            result = ProviderConfigService.create_provider(
                tokens[1],
                api_format=api_format,
                api_base=api_base,
                scope="user",
            )
            _reload_model_card_manager()
            console.print(f"[green]{result.message}[/green]")
            return

        if verb == "delete" and len(tokens) == 2:
            result = ProviderConfigService.delete_provider(
                tokens[1],
                scope="user",
            )
            _reload_model_card_manager()
            console.print(f"[green]{result.message}[/green]")
            return

        if verb == "set" and len(tokens) >= 4:
            value = " ".join(tokens[3:])
            if value.lower() in {"none", "null", "unset"}:
                value = ""
            result = ProviderConfigService.set_provider_field(
                tokens[1],
                tokens[2],
                value,
                scope="user",
            )
            _reload_model_card_manager()
            console.print(f"[green]{result.message}[/green]")
            return
    except ValueError as e:
        console.print(f"[red]{e}[/red]")
        return

    console.print(f"[grey50]{_provider_usage()}[/grey50]")


@registry.command
async def config(app: "Shell", args: str) -> None:
    """Open config panel"""
    if args.strip():
        console.print("[grey50]/config does not take arguments[/grey50]")
    await _run_config_panel(app)


@registry.command
@shell_mode_registry.command
def vim(app: "Shell", args: str) -> None:
    """Toggle vim input mode"""
    raw = args.strip().lower()
    if raw in {"", "toggle"}:
        mode = app.toggle_editor_mode()
    elif raw in {"on", "enable", "vi", "vim"}:
        mode = app.set_editor_mode(EditingMode.VI)
    elif raw in {"off", "disable", "emacs", "readline", "standard", "normal"}:
        mode = app.set_editor_mode(EditingMode.EMACS)
    else:
        console.print("[grey50]Usage: /vim [on|off][/grey50]")
        return

    if mode == EditingMode.VI:
        console.print(
            "[green]Editor mode set to vim.[/green] "
            "Use [yellow]Escape[/yellow] to switch between [bold]INSERT[/bold] and [bold]NORMAL[/bold]."
        )
        return

    console.print(
        "[green]Editor mode set to standard.[/green] "
        "Using standard readline bindings."
    )


@registry.command
@shell_mode_registry.command
async def compact(app: "Shell", args: str) -> None:
    """Compact current session context now"""
    await app.run_compaction(args.strip())


@registry.command
@shell_mode_registry.command
async def init(app: "Shell", args: str) -> None:
    """Initialize the project and generate AGENTS.md instructions"""
    extra = args.strip()
    prompt = _INIT_PROJECT_PROMPT
    if extra:
        prompt = f"{prompt}\n\nAdditional context from the user:\n{extra}"

    from we0_agent.ui.prompt import (
        PromptMode,
        PromptStatus,
        UserInput,
        get_current_prompt_indicator,
        _PLAN_EXIT_REMINDER,
    )

    _mode, status = get_current_prompt_indicator()
    system_reminders: list[str] = []
    if status == PromptStatus.PLAN:
        system_reminders.append(_PLAN_EXIT_REMINDER)
        status = PromptStatus.DEFAULT

    await app.run_command(
        UserInput(
            mode=PromptMode.AGENT,
            command=prompt,
            status=status,
            override_agent="build",
            system_reminders=system_reminders,
        ),
        interactive_keyboard=True,
    )


@registry.command
@shell_mode_registry.command
async def resume(app: "Shell", args: str) -> None:
    """Resume a previous session"""
    raw = args.strip()
    current_session_id = getattr(app, "_session_id", None)

    if raw:
        row = await Session.get(raw)
        if row is None:
            console.print(f"[red]Session not found:[/red] {raw}")
            return
        if row.project_id != Instance.project().id:
            console.print("[red]Session belongs to a different project and cannot be resumed here[/red]")
            return
        switch_session = getattr(app, "_switch_foreground_session", None)
        if callable(switch_session):
            await switch_session(row.id, repaint=True)
            return
        app._session_id = row.id
        await repaint_session_transcript(row.id, show_welcome=True, app_name=getattr(app, "name", "we0"))
        sync_tokens = getattr(app, "sync_session_context_tokens", None)
        if callable(sync_tokens):
            await sync_tokens(row.id)
        return

    choices = await _list_recent_sessions()
    if not choices:
        console.print("[yellow]No sessions available to resume in this project[/yellow]")
        return

    selected = await _pick_session(choices, current_session_id=current_session_id)
    if selected is None:
        console.print("[grey50]Resume canceled[/grey50]")
        return

    switch_session = getattr(app, "_switch_foreground_session", None)
    if callable(switch_session):
        await switch_session(selected.session_id, repaint=True)
        return

    app._session_id = selected.session_id
    await repaint_session_transcript(
        selected.session_id,
        show_welcome=True,
        app_name=getattr(app, "name", "we0"),
    )
    sync_tokens = getattr(app, "sync_session_context_tokens", None)
    if callable(sync_tokens):
        await sync_tokens(selected.session_id)

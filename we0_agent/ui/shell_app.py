
from __future__ import annotations

import asyncio
import shlex
import sys
from collections.abc import Awaitable, Coroutine
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Any

from loguru import logger
from prompt_toolkit.enums import EditingMode

from we0_agent.common.constants.constants import AgentMode, ChannelSource, Constants
from we0_agent.common.domain.entities.loop_input import LoopInput
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.background.cron_scheduler import CronSchedulerManager
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.commands import (
    CommandRegistry,
    CommandSurface,
    CommandSpec,
    CommandTemplateRenderer,
    ModelReferenceParser,
)
import aiofiles

from we0_agent.core.permission.permission import get_permission_state, PermissionNext
from we0_agent.core.project.bootstrap import (
    instance_bootstrap_background,
    instance_bootstrap_foreground,
)
from we0_agent.core.project.instance import Instance
from we0_agent.common.domain.entities.skill_card import SkillCard
from we0_agent.core.skills.skills_scanner import skill_scanner
from we0_agent.core.utils.markdown_frontmatter import MarkdownFrontmatterParser
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.btw import ask_btw
from we0_agent.core.session.foreground_session import foreground_session_store
from we0_agent.core.session.compaction import ManualCompactionGate
from we0_agent.core.session.helper.loop_helper import PromptInput, extract_markers, resolve_prompt_parts
from we0_agent.core.session.message import AssistantMessage, CompactionPart, FilePart, MessageModel, TextPart, \
    UserMessage
from we0_agent.core.session.prompt import SessionPrompt
from we0_agent.core.session.session import Session
from we0_agent.core.session.status import SessionStatus
from we0_agent.core.storage import db as storage_db
from we0_agent.core.storage.cron_storage import CronStorageState
from we0_agent.core.team.runtime import TeamRuntimeRecovery
from we0_agent.core.team.teammate_manager import teammate_manager
from we0_agent.ui.activity_status import ActivityStatus
from we0_agent.ui.btw_panel import BtwPanel
from we0_agent.ui.console import console
from we0_agent.ui.inline_completer import CompletionItem
from we0_agent.ui.config_panel import ConfigPanelController
from we0_agent.ui.mcp_panel import McpPanelController
from we0_agent.ui.provider_panel import ProviderPanelController
from we0_agent.ui.prompt import (
    build_waiting_prompt_hint,
    CustomPromptSession,
    PromptMode,
    PromptStatus,
    get_current_prompt_indicator,
    set_current_prompt_hint,
    UserInput,
    set_current_prompt_indicator,
    set_context_tokens,
    set_current_model_label,
    set_processing_state,
    set_thinking_stream_enabled,
    toast,
)
from we0_agent.ui.slash import (
    ShellExit,
    SlashCommand,
    parse_slash_command_call,
    registry as shell_slash_registry,
)
from we0_agent.ui.tasks_panel import TaskPanelController, build_task_snapshot
from we0_agent.ui.transcript import (
    load_session_visible_token_total,
    repaint_session_transcript,
    render_session_transcript,
)
from we0_agent.ui.visualize import LiveView
from we0_agent.ui.welcome import WelcomeInfoItem, build_default_info_items, print_welcome_card

_IMAGE_EXTENSIONS = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
}


def _estimate_turn_request_tokens(parts: list[Any]) -> int:
    estimated = 0
    for part in parts:
        if isinstance(part, TextPart):
            text = part.text.strip()
            if text:
                estimated += max(1, len(text) // 4)
            continue
        if isinstance(part, FilePart):
            estimated += 85
            continue
        if isinstance(part, CompactionPart):
            prompt = (part.prompt or "").strip()
            if prompt:
                estimated += max(1, len(prompt) // 4)
    return estimated


@dataclass(slots=True)
class PendingShellContext:
    command: str
    stdout: str
    stderr: str
    exit_code: int
    inject: bool = True


class Shell:
    def __init__(
            self,
            *,
            name: str = "we0",
            welcome_info: list[WelcomeInfoItem] | None = None,
            session_id: str | None = None,
    ) -> None:
        self.name = name
        self._welcome_info = list(welcome_info or [])
        self._session_id = session_id
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._command_queue: asyncio.Queue[UserInput] = asyncio.Queue()
        self._command_worker_task: asyncio.Task[None] | None = None
        self._active_command: bool = False
        self._bus_unsubs: list[Any] = []
        self._input_drafts: dict[str, str] = {}
        self._task_panel_controller = TaskPanelController()
        self._mcp_panel_controller = McpPanelController()
        self._provider_panel_controller = ProviderPanelController()
        self._config_panel_controller = ConfigPanelController()
        self._agent_command_specs: dict[str, CommandSpec] = {}
        self._agent_command_map: dict[str, CommandSpec] = {}
        self._shell_command_specs: dict[str, CommandSpec] = {}
        self._shell_command_map: dict[str, CommandSpec] = {}
        self._available_slash_commands: dict[str, SlashCommand] = {}
        self._available_shell_slash_commands: dict[str, SlashCommand] = {}
        self._available_skill_commands: dict[str, SkillCard] = {}
        self._pending_shell_context: PendingShellContext | None = None
        self._editor_mode: EditingMode = EditingMode.EMACS
        self._prompt_session: CustomPromptSession | None = None
        self._notification_watcher_attached: bool = False
        self._pending_background_watch_sessions: set[str] = set()
        self._team_recovery_attempted: set[str] = set()
        self._cron_recovery_attempted: set[str] = set()
        self._pending_prompt_spacing: int = 0
        self._runtime_init_task: asyncio.Task[None] | None = None
        self._runtime_init_error: str | None = None
        self._last_terminal_columns: int = self._current_terminal_columns()
        self._refresh_slash_commands()

    @property
    def available_slash_commands(self) -> dict[str, SlashCommand]:
        return self._available_slash_commands

    def _get_session_draft(self, session_id: str | None = None) -> str:
        sid = session_id or self._session_id
        if sid is None:
            return ""
        return self._input_drafts.get(sid, "")

    def _set_session_draft(self, text: str, *, session_id: str | None = None) -> None:
        sid = session_id or self._session_id
        if sid is None:
            return
        if text:
            self._input_drafts[sid] = text
            return
        self._input_drafts.pop(sid, None)

    def _queue_prompt_spacing(self, *, lines: int = 1) -> None:
        if lines <= 0:
            return
        self._pending_prompt_spacing = max(self._pending_prompt_spacing, lines)

    def attach_runtime_initialization(self, task: asyncio.Task[None] | None) -> None:
        self._runtime_init_task = task
        self._runtime_init_error = None
        if task is None:
            return

        def _done(completed: asyncio.Task[None]) -> None:
            try:
                completed.result()
            except asyncio.CancelledError:
                return
            except Exception as exc:
                self._runtime_init_error = f"{type(exc).__name__}: {exc}"
                logger.error("[TUI] runtime initialization failed: {}", self._runtime_init_error, exc_info=True)

        task.add_done_callback(_done)

    async def _await_runtime_initialization(self) -> bool:
        task = self._runtime_init_task
        if task is None:
            return True
        try:
            await task
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._runtime_init_error = f"{type(exc).__name__}: {exc}"
            console.print(f"[red]Initialization failed: {exc}[/red]")
            return False
        return True

    @staticmethod
    def _current_terminal_columns() -> int:
        import shutil
        return shutil.get_terminal_size().columns

    async def _repaint_on_resize_if_needed(self) -> bool:
        """检测终端宽度变化，若变化则 repaint transcript。返回是否触发了 repaint。"""
        new_cols = self._current_terminal_columns()
        if new_cols == self._last_terminal_columns:
            return False
        self._last_terminal_columns = new_cols
        if self._session_id is None:
            return False
        await repaint_session_transcript(
            self._session_id, show_welcome=True, app_name=self.name,
        )
        await self._suppress_prompt_team_notices_just_repainted(self._session_id)
        return True

    def _flush_prompt_spacing(self) -> None:
        if self._pending_prompt_spacing <= 0:
            return
        for _ in range(self._pending_prompt_spacing):
            console.print()
        self._pending_prompt_spacing = 0

    @staticmethod
    async def _session_has_pending_followup(session_id: str) -> bool:
        messages = await Session.stream_messages(session_id)
        last_user, last_user_idx, _last_assistant, _last_assistant_idx, _last_finished, _tasks = extract_markers(
            messages
        )
        if last_user is None:
            return False
        if last_user.variant == "team_message":
            return False
        return not any(
            isinstance(mwp.info, AssistantMessage)
            and mwp.info.parent_id == last_user.id
            and bool(mwp.info.finish)
            and mwp.info.finish not in ("tool-calls", "unknown")
            for mwp in messages[last_user_idx + 1:]
        )

    def open_tasks_panel(self) -> None:
        self._task_panel_controller.open()

    def open_mcp_panel(self) -> None:
        self._mcp_panel_controller.open()

    def open_provider_panel(self) -> None:
        self._provider_panel_controller.open()

    def open_config_panel(self) -> None:
        self._config_panel_controller.open()

    def _command_root(self) -> str:
        try:
            return str(Path(Instance.directory()).resolve())
        except LookupError:
            return str(Path.cwd().resolve())

    def _default_model(self) -> MessageModel:
        project_root = self._command_root()
        mgr = model_card_manager
        try:
            provider_id = mgr.default_provider_for_project(project_root)
            model_id = mgr.default_model_for_project(project_root)
            mc = mgr.find_model(
                model_id,
                provider_id,
                project_root=project_root,
            )
            return MessageModel(provider_id=mc.provider_id or "", model_id=mc.id)
        except Exception:
            fallback_models = mgr.get_all_models(kind="chat", project_root=project_root)
            for model in fallback_models:
                if model.provider_id:
                    return MessageModel(provider_id=model.provider_id, model_id=model.id)
        raise KeyError("no enabled chat models available")

    async def _session_model_or_default(self, session_id: str) -> MessageModel:
        try:
            return await Session.get_last_model(session_id)
        except Exception:
            return self._default_model()

    @staticmethod
    def _placeholder_slash_command(command: CommandSpec, surface: CommandSurface) -> SlashCommand:
        return SlashCommand(
            name=command.name,
            description=command.description_for(surface),
            func=lambda *_args, **_kwargs: None,
            aliases=list(command.aliases),
        )

    def _refresh_slash_commands(self) -> None:
        cwd = self._command_root()
        agent_commands = CommandRegistry.list_for_surface(surface="tui", cwd=cwd)
        shell_commands = CommandRegistry.list_for_surface(surface="shell", cwd=cwd)
        self._agent_command_specs = {command.name: command for command in agent_commands}
        self._agent_command_map = CommandRegistry.build_invocation_map(agent_commands)
        self._shell_command_specs = {command.name: command for command in shell_commands}
        self._shell_command_map = CommandRegistry.build_invocation_map(shell_commands)
        self._available_slash_commands = {
            command.name: self._placeholder_slash_command(command, "tui")
            for command in agent_commands
        }
        self._available_shell_slash_commands = {
            command.name: self._placeholder_slash_command(command, "shell")
            for command in shell_commands
        }
        self._available_skill_commands = {
            s.name: s for s in skill_scanner.skills
        }
        for s in skill_scanner.skills:
            if s.name not in self._available_slash_commands:
                self._available_slash_commands[s.name] = SlashCommand(
                    name=s.name,
                    description=s.description,
                    func=lambda *_a, **_kw: None,
                )

    @property
    def editor_mode(self) -> EditingMode:
        return self._editor_mode

    def set_editor_mode(self, mode: EditingMode) -> EditingMode:
        self._editor_mode = mode
        if self._prompt_session is not None:
            self._prompt_session.set_editing_mode(mode)
        return self._editor_mode

    def _set_foreground_processing_state(
            self,
            active: bool,
            status: ActivityStatus = "responding",
            *,
            request_tokens: int | None = None,
            allow_hint_fallback: bool = False,
    ) -> None:
        set_processing_state(active, status, request_tokens=request_tokens)
        if not active:
            return

        if self._prompt_session is not None:
            hint_style, hint_text = self._prompt_session.waiting_hint()
        elif allow_hint_fallback:
            hint_style, hint_text = build_waiting_prompt_hint(PromptMode.AGENT, self._editor_mode)
        else:
            return
        set_current_prompt_hint(hint_text, style=hint_style)

    def _foreground_session_is_teammate(self) -> bool:
        session_id = (self._session_id or "").strip()
        if not session_id:
            return False
        return teammate_manager.get_teammate(session_id) is not None

    def _suppress_prompt_duplicates_from_live_view(self, view: Any) -> None:
        if self._prompt_session is None:
            return
        notice_id_getter = getattr(view, "rendered_team_notice_part_ids", None)
        suppressor = getattr(self._prompt_session, "suppress_rendered_team_notice_ids", None)
        clear_overlays = getattr(self._prompt_session, "clear_live_team_overlays", None)
        if callable(notice_id_getter) and callable(suppressor):
            suppressor(notice_id_getter())
        if callable(clear_overlays):
            clear_overlays()

    async def _suppress_prompt_team_notices_just_repainted(
            self,
            session_id: str,
    ) -> None:
        if self._prompt_session is None:
            return
        suppressor = getattr(self._prompt_session, "suppress_rendered_team_notice_ids", None)
        if not callable(suppressor):
            return
        try:
            parts = await Session.stream_recent_team_notice_parts(session_id)
        except Exception as exc:
            logger.debug(
                "[shell] failed to suppress repainted team notices session_id={} error={}: {}",
                session_id,
                type(exc).__name__,
                exc,
            )
            return
        suppressor([part.id for part in parts if part.id])

    @staticmethod
    def _prompt_flow_suffix_messages(
            *,
            messages_before: list[Any],
            messages_after: list[Any],
            skip_leading_user: bool,
    ) -> list[Any]:
        prefix_matches = len(messages_after) >= len(messages_before) and all(
            messages_after[index].info.id == messages_before[index].info.id
            for index in range(len(messages_before))
        )
        if prefix_matches:
            suffix = list(messages_after[len(messages_before):])
        else:
            seen_ids = {message.info.id for message in messages_before}
            suffix = [message for message in messages_after if message.info.id not in seen_ids]
        if skip_leading_user and suffix and isinstance(suffix[0].info, UserMessage):
            suffix = suffix[1:]
        return suffix

    async def _print_prompt_flow_suffix(
            self,
            session_id: str,
            *,
            messages_before: list[Any],
            skip_leading_user: bool,
    ) -> None:
        messages_after = await Session.stream_messages(session_id)
        suffix = self._prompt_flow_suffix_messages(
            messages_before=messages_before,
            messages_after=messages_after,
            skip_leading_user=skip_leading_user,
        )
        if not suffix:
            return
        renderable = render_session_transcript(suffix, session_id=session_id)
        remember_overlay = getattr(self._prompt_session, "remember_foreground_overlay_renderable", None)
        if callable(remember_overlay):
            remember_overlay(renderable)
            return
        console.print(renderable)

    def toggle_editor_mode(self) -> EditingMode:
        next_mode = EditingMode.VI if self._editor_mode != EditingMode.VI else EditingMode.EMACS
        return self.set_editor_mode(next_mode)

    def _print_goodbye(self) -> None:
        console.print("Bye!")
        if self._session_id:
            console.print("Resume this session with:")
            console.print(f"we0 --resume {self._session_id}")

    async def sync_session_context_tokens(self, session_id: str | None = None) -> int:
        sid = session_id or self._session_id
        if not sid:
            set_context_tokens(0)
            return 0
        try:
            total = await load_session_visible_token_total(sid)
        except LookupError:
            set_context_tokens(0)
            return 0
        set_context_tokens(total)
        return total

    async def _switch_foreground_session(self, session_id: str, *, repaint: bool = True) -> None:
        if not session_id:
            return
        previous_session_id = self._session_id
        self._session_id = session_id
        if previous_session_id and previous_session_id != session_id:
            foreground_session_store.clear(previous_session_id)
        foreground_session_store.set(session_id)
        await self._recover_team_runtime(session_id)
        await self._restore_session_cron_runtime(session_id)
        if repaint:
            await repaint_session_transcript(session_id, show_welcome=True, app_name=self.name)
            await self._suppress_prompt_team_notices_just_repainted(session_id)
        await self.sync_session_context_tokens(session_id)
        await self._sync_session_runtime_preferences(session_id)

    def _summarize_live_tasks(self, *, include_foreground_note: bool = True) -> str:
        snapshot = build_task_snapshot()
        lines: list[str] = []
        if not snapshot.items:
            lines.append("No background tasks.")
        else:
            counts: list[str] = []
            if snapshot.active_shells:
                counts.append(f"{snapshot.active_shells} active shell" + ("s" if snapshot.active_shells != 1 else ""))
            if snapshot.active_agents:
                counts.append(f"{snapshot.active_agents} active agent" + ("s" if snapshot.active_agents != 1 else ""))
            if not counts:
                counts.append("0 active tasks")
            lines.append("Background tasks: " + " · ".join(counts))

            for item in snapshot.items[:4]:
                lines.append(f"- {item.title} ({item.status})")
            if len(snapshot.items) > 4:
                lines.append(f"- … {len(snapshot.items) - 4} more task(s)")

        if include_foreground_note:
            lines.append("The current command is running in the foreground and is not shown here.")
        return "\n".join(lines)

    async def _handle_live_command(self, text: str, *, session_id: str | None = None) -> str | None:
        _ = session_id
        cmd_call = parse_slash_command_call(text, known_command_names=self._agent_command_map.keys())
        if cmd_call is None:
            return None

        name, args = cmd_call
        command = self._agent_command_map.get(name)
        if command is None:
            return f'Unknown slash command "/{name}".'

        if command.name == "tasks":
            if args.strip():
                return (
                        "/tasks does not take arguments.\n"
                        + self._summarize_live_tasks()
                )
            return self._summarize_live_tasks()

        return (
            f"/{command.name} is not available while a command is running. "
            "Wait for the current run to finish or press Esc to stop it."
        )

    async def _ensure_session(self) -> tuple[str, bool]:
        if self._session_id is not None:
            await self._recover_team_runtime(self._session_id)
            await self._restore_session_cron_runtime(self._session_id)
            await self._sync_session_runtime_preferences(self._session_id)
            return self._session_id, False
        row = await Session.create()
        self._session_id = row.id
        await self._sync_session_runtime_preferences(row.id)
        return row.id, True

    async def _sync_session_runtime_preferences(self, session_id: str | None = None) -> None:
        sid = session_id or self._session_id
        if sid:
            try:
                config = await Session.get_config(sid)
                set_current_model_label(f"{config.model.provider_id}/{config.model.model_id}")
                set_thinking_stream_enabled(config.thinking_enabled)
                if self._prompt_session is not None:
                    self._prompt_session.refresh_runtime_preferences()
                return
            except Exception:
                pass

        try:
            project_root = self._command_root()
            settings = SettingsStore.current(project_root)
            provider_id = model_card_manager.default_provider_for_project(project_root)
            model_id = model_card_manager.default_model_for_project(project_root)
            set_current_model_label(f"{provider_id}/{model_id}")
            set_thinking_stream_enabled(bool(settings.common.chat.reasoning.enabled))
            if self._prompt_session is not None:
                self._prompt_session.refresh_runtime_preferences()
        except Exception:
            set_current_model_label("")
            set_thinking_stream_enabled(False)
            if self._prompt_session is not None:
                self._prompt_session.refresh_runtime_preferences()

    async def _recover_team_runtime(self, session_id: str) -> None:
        if session_id in self._team_recovery_attempted:
            return
        self._team_recovery_attempted.add(session_id)
        try:
            await TeamRuntimeRecovery.recover_for_session(session_id)
        except Exception:
            logger.exception("[TUI] failed to recover team runtime for session={}", session_id)

    async def _restore_session_cron_runtime(self, session_id: str) -> None:
        if session_id in self._cron_recovery_attempted:
            return

        try:
            has_tasks = bool(await CronStorageState.get_all_tasks(session_id))
        except Exception:
            logger.exception("[TUI] failed to inspect cron storage for session={}", session_id)
            return

        if not has_tasks:
            self._cron_recovery_attempted.add(session_id)
            return

        try:
            CronSchedulerManager.get_or_create(session_id).start()
        except Exception:
            logger.exception("[TUI] failed to restore cron scheduler for session={}", session_id)
            return

        self._cron_recovery_attempted.add(session_id)

    async def _build_prompt_input(
            self,
            *,
            session_id: str,
            model: MessageModel,
            parts: list[Any],
            no_reply: bool = False,
            override_agent: str | None | None = None,
            use_session_agent: bool = True,
    ) -> PromptInput:
        if use_session_agent:
            agent: str | None = await Session.get_last_user_agent(session_id)
        else:
            agent = override_agent
        return PromptInput(
            session_id=session_id,
            model=model,
            agent=agent,
            no_reply=no_reply,
            parts=parts,
            mode=AgentMode.TUI,
            source=ChannelSource.TUI,
        )

    async def run_compaction(self, custom_prompt: str = "") -> bool:
        session_id = self._session_id
        if not session_id:
            console.print("[yellow]No active session to summarize.[/yellow]")
            return False
        if not await self._await_runtime_initialization():
            return False
        decision = await ManualCompactionGate.decision(session_id)
        if decision is not None:
            console.print(f"[yellow]{decision.message}[/yellow]")
            return False

        messages = await Session.stream_messages(session_id)
        if not any(isinstance(mwp.info, UserMessage) for mwp in messages):
            console.print("[yellow]No conversation history to summarize in the current session.[/yellow]")
            return False

        model = await self._session_model_or_default(session_id)

        try:
            compaction_parts = [
                CompactionPart(
                    id="",
                    message_id="",
                    session_id="",
                    auto=False,
                    prompt=custom_prompt or None,
                )
            ]
            prompt_input = await self._build_prompt_input(
                session_id=session_id,
                model=model,
                parts=compaction_parts,
            )
            request_tokens = _estimate_turn_request_tokens(compaction_parts)
            return await self._run_prompt_flow(
                session_id=session_id,
                prompt_input=prompt_input,
                interactive_keyboard=True,
                processing_status="compacting",
                streaming_updates=True,
                request_tokens=request_tokens,
            )
        except Exception as e:
            console.print(f"[red]Failed to summarize session: {e}[/red]")
            return False

    async def _run_prompt_flow(
            self,
            *,
            session_id: str,
            prompt_input: PromptInput,
            interactive_keyboard: bool,
            processing_status: ActivityStatus = "responding",
            streaming_updates: bool = True,
            request_tokens: int | None = None,
    ) -> bool:
        cancel_event = asyncio.Event()
        messages_before = await Session.stream_messages(session_id) if interactive_keyboard else []

        async def _queue_live_user_message(target_session_id: str, text: str) -> None:
            # 在同一 session 内插入用户消息，不新起 loop；由当前 busy loop 在下一步消费。
            await SessionPrompt.prompt(
                await self._build_prompt_input(
                    session_id=target_session_id,
                    model=await self._session_model_or_default(target_session_id),
                    no_reply=True,
                    parts=await resolve_prompt_parts(text),
                )
            )

        async def _btw_handler(target_session_id: str, question: str, panel: BtwPanel) -> None:
            history = await Session.stream_messages(target_session_id)
            result = await ask_btw(question, target_session_id, history)
            if result.answer:
                panel.finish(result.answer)
            else:
                panel.finish_error(result.error or "Failed to get answer.")

        slash_completions = [
            CompletionItem(
                text=f"/{cmd.name} ",
                display=f"/{cmd.name}",
                description=cmd.description,
            )
            for cmd in self._available_slash_commands.values()
        ] if interactive_keyboard else None

        try:
            file_root = Path(Instance.directory()) if interactive_keyboard else None
        except LookupError:
            file_root = Path.cwd() if interactive_keyboard else None

        view = LiveView(
            session_id=session_id,
            cancel_event=cancel_event,
            interactive_keyboard=interactive_keyboard,
            streaming_updates=streaming_updates,
            delta_final_output=True,
            print_final_render=not interactive_keyboard,
            session_queue_user_message_cb=_queue_live_user_message if interactive_keyboard else None,
            session_command_handler=(
                lambda target_session_id, text: self._handle_live_command(text, session_id=target_session_id)
            ) if interactive_keyboard else None,
            session_btw_handler=_btw_handler if interactive_keyboard else None,
            draft_provider=lambda: self._get_session_draft(session_id),
            draft_setter=lambda text: self._set_session_draft(text, session_id=session_id),
            session_draft_provider=self._get_session_draft if interactive_keyboard else None,
            session_draft_setter=(
                lambda target_session_id, text: self._set_session_draft(
                    text,
                    session_id=target_session_id,
                )
            ) if interactive_keyboard else None,
            session_switch_cb=(
                lambda target_session_id: self._switch_foreground_session(target_session_id, repaint=False)
            ) if interactive_keyboard else None,
            idle_status=processing_status if not interactive_keyboard else None,
            default_content_status=processing_status,
            slash_completions=slash_completions,
            file_root=file_root,
        )

        async def _run_session_prompt() -> None:
            try:
                await SessionPrompt.prompt(prompt_input)
                while (
                        interactive_keyboard
                        and not cancel_event.is_set()
                        and await self._session_has_pending_followup(session_id)
                ):
                    await SessionPrompt.loop(LoopInput(session_id=session_id))
            except Exception as e:
                console.print(f"[red]Error: {e}[/red]")
            finally:
                # btw 面板存在时不立即结束 LiveView，等用户 dismiss 后再退出
                if view._btw_panel is not None and view._btw_panel.is_visible:
                    view._pending_idle_exit = True
                    view._need_recompose = True
                else:
                    cancel_event.set()

        async def _watch_cancel() -> None:
            await cancel_event.wait()
            SessionPrompt.cancel(session_id)

        self._active_command = True
        self._set_foreground_processing_state(
            True,
            processing_status,
            request_tokens=request_tokens,
            allow_hint_fallback=interactive_keyboard,
        )
        try:
            await asyncio.gather(_run_session_prompt(), view.run(), _watch_cancel())
        except Exception as e:
            console.print(f"[red]Unexpected error: {e}[/red]")
            return False
        finally:
            self._active_command = False
            if interactive_keyboard:
                await self._print_prompt_flow_suffix(
                    session_id,
                    messages_before=messages_before,
                    skip_leading_user=True,
                )
                self._suppress_prompt_duplicates_from_live_view(view)
            self._set_foreground_processing_state(False)
            self._last_terminal_columns = self._current_terminal_columns()
            self._start_background_task(self._sync_session_runtime_preferences(session_id))
            if session_id in self._pending_background_watch_sessions:
                self._maybe_start_background_watch(session_id)
        return True

    def _consume_pending_shell_context_part(self) -> TextPart | None:
        context = self._pending_shell_context
        self._pending_shell_context = None
        if context is None or not context.inject:
            return None

        sections = [
            "The user previously executed the following bash command in shell mode:",
            "```bash",
            context.command,
            "```",
        ]
        if context.stdout.strip():
            sections.extend([
                "stdout:",
                "```text",
                context.stdout.rstrip(),
                "```",
            ])
        if context.stderr.strip():
            sections.extend([
                "stderr:",
                "```text",
                context.stderr.rstrip(),
                "```",
            ])
        sections.append(f"exit_code: {context.exit_code}")
        return TextPart(
            id="",
            message_id="",
            session_id="",
            text="\n".join(sections),
        )

    async def _resolve_user_parts(self, user_input: UserInput | str) -> list[Any]:
        if isinstance(user_input, UserInput):
            command = user_input.command
            images = user_input.images
            mode = user_input.mode
            system_reminders = list(user_input.system_reminders)
        else:
            command = user_input
            images = []
            mode = PromptMode.AGENT
            system_reminders = []

        parts: list[Any] = []
        pending_shell_part = self._consume_pending_shell_context_part() if mode == PromptMode.AGENT else None
        if pending_shell_part is not None:
            parts.append(pending_shell_part)
        for reminder in system_reminders:
            parts.append(TextPart(id="", message_id="", session_id="", text=reminder))
        parts.extend(_image_parts_from_payloads(images))
        parts.extend(await resolve_prompt_parts(command))
        return parts

    async def run(self, command: str | None = None) -> bool:
        if command is not None:
            return await self.run_command(command)

        await self._await_runtime_initialization()
        self._refresh_slash_commands()
        if self._session_id is not None:
            await self._switch_foreground_session(self._session_id, repaint=True)
            self._queue_prompt_spacing(lines=2)
        else:
            await self.sync_session_context_tokens(self._session_id)
            await self._sync_session_runtime_preferences()
            print_welcome_card(
                name=self.name,
                info_items=build_default_info_items(session_id=self._session_id) + self._welcome_info,
                session_id=self._session_id,
            )
            console.print()  # 欢迎信息和输入框之间加空行
        await self._ensure_command_worker()
        self._attach_notification_watcher()

        with CustomPromptSession(
                agent_mode_slash_commands=list(self._available_slash_commands.values()),
                shell_mode_slash_commands=list(self._available_shell_slash_commands.values()),
                editing_mode=self._editor_mode,
                session_id_provider=lambda: self._session_id,
                draft_provider=lambda: self._get_session_draft(),
                draft_setter=lambda text: self._set_session_draft(text),
                task_panel_controller=self._task_panel_controller,
                mcp_panel_controller=self._mcp_panel_controller,
                provider_panel_controller=self._provider_panel_controller,
                config_panel_controller=self._config_panel_controller,
        ) as prompt_session:
            self._prompt_session = prompt_session
            try:
                ctrl_c_armed_until = 0.0
                while True:
                    try:
                        await self._repaint_on_resize_if_needed()
                        self._flush_prompt_spacing()
                        user_input = await prompt_session.prompt()
                    except KeyboardInterrupt:
                        now = monotonic()
                        if now <= ctrl_c_armed_until:
                            self._print_goodbye()
                            break
                        ctrl_c_armed_until = now + 2.0
                        toast("Press Ctrl-C again to exit", duration=2.0, topic="ctrl-c-exit", immediate=True)
                        continue
                    except EOFError:
                        self._print_goodbye()
                        break

                    ctrl_c_armed_until = 0.0
                    if not user_input:
                        continue

                    if user_input.resume_background_live_view:
                        await self._watch_resumed_session()
                        continue

                    switch_session_id = user_input.switch_session_id
                    if switch_session_id:
                        await self._switch_foreground_session(switch_session_id)
                        self._queue_prompt_spacing(lines=2)
                        continue

                    if user_input.command in ["exit", "quit"]:
                        self._print_goodbye()
                        break

                    if user_input.mode == PromptMode.SHELL:
                        try:
                            await self._run_shell_command(user_input.command)
                        except ShellExit:
                            self._print_goodbye()
                            break
                        prompt_session.restore_agent_mode()
                        self._queue_prompt_spacing()
                        continue

                    if cmd_call := parse_slash_command_call(
                            user_input.command,
                            known_command_names=self._agent_command_map.keys(),
                    ):
                        try:
                            await self._run_slash_command(cmd_call[0], cmd_call[1])
                        except ShellExit:
                            self._print_goodbye()
                            break
                        self._queue_prompt_spacing()
                        continue

                    if user_input.mode == PromptMode.AGENT and user_input.status == PromptStatus.PLAN:
                        try:
                            await self._run_plan_command(user_input.command)
                        except ShellExit:
                            self._print_goodbye()
                            break
                        self._queue_prompt_spacing(lines=2)
                        continue

                    await self.run_command(user_input, interactive_keyboard=True)
                    self._queue_prompt_spacing(lines=2)
            finally:
                foreground_session_store.clear(self._session_id)
                self._prompt_session = None
                await self._stop_command_worker()
                CronSchedulerManager.stop_all()

        return True

    async def _run_plan_command(self, command: str) -> None:
        command = command.strip()
        if not command:
            return
        if not await self._await_runtime_initialization():
            return

        session_id, _ = await self._ensure_session()
        model = await self._session_model_or_default(session_id)
        resolved_parts = await resolve_prompt_parts(command)
        prompt_input = await self._build_prompt_input(
            session_id=session_id,
            model=model,
            parts=resolved_parts,
            override_agent="plan",
            use_session_agent=False,
        )
        request_tokens = _estimate_turn_request_tokens(resolved_parts)
        await self._run_prompt_flow(
            session_id=session_id,
            prompt_input=prompt_input,
            interactive_keyboard=True,
            processing_status="responding",
            request_tokens=request_tokens,
        )

    async def _run_shell_command(self, command: str) -> None:
        if not command.strip():
            return

        self._refresh_slash_commands()
        if cmd_call := parse_slash_command_call(command, known_command_names=self._shell_command_map.keys()):
            if self._shell_command_map.get(cmd_call[0]) is not None:
                await self._run_slash_command(cmd_call[0], cmd_call[1])
                return
            else:
                console.print(f'[yellow]"/{cmd_call[0]}" is not available in shell mode.[/yellow]')
                return

        stripped_cmd = command.strip()
        try:
            split_cmd = shlex.split(stripped_cmd)
        except ValueError:
            split_cmd = []
        if split_cmd and len(split_cmd) == 2 and split_cmd[0] == "cd":
            console.print(
                "[yellow]Warning: Directory changes are not preserved across command executions.[/yellow]"
            )
            return

        try:
            proc = await asyncio.create_subprocess_shell(
                command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout_bytes, stderr_bytes = await proc.communicate()
            stdout_text = stdout_bytes.decode(errors="replace") if stdout_bytes else ""
            stderr_text = stderr_bytes.decode(errors="replace") if stderr_bytes else ""
            if stdout_text:
                print(stdout_text, end="")
            if stderr_text:
                print(stderr_text, end="", file=sys.stderr)
            self._pending_shell_context = PendingShellContext(
                command=command,
                stdout=stdout_text,
                stderr=stderr_text,
                exit_code=proc.returncode or 0,
                inject=bool(stdout_text.strip()),
            )
        except Exception as e:
            self._pending_shell_context = None
            console.print(f"[red]Failed to run shell command: {e}[/red]")

    async def _run_slash_command(self, name: str, args: str) -> None:
        self._refresh_slash_commands()
        command_spec = self._agent_command_map.get(name)
        if command_spec is None:
            if name in self._available_skill_commands:
                await self._run_skill_command(name, args)
                return
            console.print(
                f'[red]Unknown slash command "/{name}", type "/" for all available commands[/red]'
            )
            return

        if command_spec.kind == "markdown":
            rendered = await CommandTemplateRenderer.render(
                command_spec,
                args,
                cwd=self._command_root(),
            )
            _mode, status = get_current_prompt_indicator()
            await self.run_command(
                UserInput(
                    mode=PromptMode.AGENT,
                    command=rendered,
                    status=status,
                    override_agent=command_spec.agent,
                    override_model=ModelReferenceParser.parse(command_spec.model),
                ),
                interactive_keyboard=True,
            )
            return

        command = shell_slash_registry.find_command(name)
        if command is None:
            console.print(
                f'[red]Unknown slash command "/{name}", type "/" for all available commands[/red]'
            )
            return

        try:
            ret = command.func(self, args)
            if isinstance(ret, Awaitable):
                await ret
        except ShellExit:
            raise
        except NotImplementedError:
            raise
        except (asyncio.CancelledError, KeyboardInterrupt):
            console.print("[red]Interrupted by user[/red]")
        except Exception as e:
            console.print(f"[red]Unknown error: {e}[/red]")

    async def _run_skill_command(self, name: str, arguments: str) -> None:
        skill_card = await skill_scanner.resolve_skill(name)
        if skill_card is None:
            available = [s.name for s in await skill_scanner.list_skills()]
            console.print(
                f'[red]Unknown skill "${name}". '
                f'Available: {", ".join(available) if available else "(none)"}[/red]'
            )
            return

        async with aiofiles.open(skill_card.location, mode="r") as f:
            content = await f.read()
        body = MarkdownFrontmatterParser.parse(content, require_frontmatter=True).body

        rendered = await CommandTemplateRenderer.render(
            CommandSpec(
                name=skill_card.name,
                kind="markdown",
                surfaces=frozenset({"tui"}),
                description=skill_card.description,
                template=body,
            ),
            arguments,
            cwd=self._command_root(),
        )

        _mode, status = get_current_prompt_indicator()
        await self.run_command(
            UserInput(
                mode=PromptMode.AGENT,
                command=rendered,
                status=status,
            ),
            interactive_keyboard=True,
        )

    def _attach_notification_watcher(self) -> None:
        """Only the foreground session can drive terminal rendering."""
        if self._notification_watcher_attached:
            return

        def _on_session_status(msg: Any) -> None:
            p = msg.payload
            if p.session_id != self._session_id:
                return
            status_type = p.status.get("type")
            if status_type == "idle":
                if self._prompt_session is not None and not self._active_command:
                    self._set_foreground_processing_state(False)
                self._pending_background_watch_sessions.discard(p.session_id)
                return
            if status_type != "busy":
                return
            if self._prompt_session is not None and not self._active_command:
                request_live_view = getattr(self._prompt_session, "request_background_live_view", None)
                if self._foreground_session_is_teammate() and callable(request_live_view):
                    if request_live_view():
                        return
                self._set_foreground_processing_state(True, "responding")
                return
            self._pending_background_watch_sessions.add(p.session_id)
            self._maybe_start_background_watch(p.session_id, assume_busy=True)

        self._bus_unsubs.append(Bus.subscribe(BusEvents.SessionStatus, _on_session_status))
        self._notification_watcher_attached = True

    async def _watch_resumed_session(self) -> None:
        """为空闲唤醒的 session 创建 LiveView，等待 loop 结束后取消订阅。"""
        sid = self._session_id
        if sid is None:
            return
        try:
            if SessionStatus.get(sid).type != "busy":
                await repaint_session_transcript(sid, show_welcome=True, app_name=self.name)
                await self._suppress_prompt_team_notices_just_repainted(sid)
                self._queue_prompt_spacing(lines=2)
                return
        except LookupError:
            return

        is_team = self._foreground_session_is_teammate()

        async def _queue_live_user_message(target_session_id: str, text: str) -> None:
            await SessionPrompt.prompt(
                await self._build_prompt_input(
                    session_id=target_session_id,
                    model=await self._session_model_or_default(target_session_id),
                    no_reply=True,
                    parts=await resolve_prompt_parts(text),
                )
            )

        self._active_command = True
        self._set_foreground_processing_state(
            True, "responding", allow_hint_fallback=is_team,
        )
        cancel_event = asyncio.Event()
        if is_team:
            slash_completions = [
                CompletionItem(
                    text=f"/{cmd.name} ",
                    display=f"/{cmd.name}",
                    description=cmd.description,
                )
                for cmd in self._available_slash_commands.values()
            ]
            try:
                file_root = Path(Instance.directory())
            except LookupError:
                file_root = Path.cwd()
            view = LiveView(
                session_id=sid,
                cancel_event=cancel_event,
                interactive_keyboard=True,
                streaming_updates=True,
                session_queue_user_message_cb=_queue_live_user_message,
                session_command_handler=lambda target_session_id, text: self._handle_live_command(
                    text, session_id=target_session_id
                ),
                draft_provider=lambda: self._get_session_draft(sid),
                draft_setter=lambda text: self._set_session_draft(text, session_id=sid),
                session_draft_provider=self._get_session_draft,
                session_draft_setter=lambda target_session_id, text: self._set_session_draft(
                    text, session_id=target_session_id,
                ),
                session_switch_cb=lambda target_session_id: self._switch_foreground_session(
                    target_session_id, repaint=False,
                ),
                show_thinking_footer=False,
                slash_completions=slash_completions,
                file_root=file_root,
                auto_exit_on_idle=True,
            )
        else:
            view = LiveView(
                session_id=sid,
                cancel_event=cancel_event,
                interactive_keyboard=False,
                streaming_updates=True,
                draft_provider=lambda: self._get_session_draft(sid),
                draft_setter=lambda text: self._set_session_draft(text, session_id=sid),
                idle_status="responding",
                show_thinking_footer=False,
            )
        try:
            await view.run()
        finally:
            self._active_command = False
            self._set_foreground_processing_state(False)
            self._suppress_prompt_duplicates_from_live_view(view)
            # team 模式：watch 结束后切回 lead session
            if is_team:
                teammate = teammate_manager.get_teammate(sid)
                lead_sid = teammate.lead_session_id if teammate is not None else None
                if lead_sid and lead_sid != self._session_id:
                    await self._switch_foreground_session(lead_sid)
            self._queue_prompt_spacing(lines=2)

    async def run_command(self, user_input: str | UserInput, *, interactive_keyboard: bool = True) -> bool:
        logger.info("[TUI] run_command called with input={}",
                    user_input if isinstance(user_input, str) else user_input.command)
        if not await self._await_runtime_initialization():
            return False
        session_id, _ = await self._ensure_session()
        if interactive_keyboard:
            foreground_session_store.set(session_id)
        await self._sync_session_runtime_preferences(session_id)
        model = await self._session_model_or_default(session_id)
        override_agent = user_input.override_agent if isinstance(user_input, UserInput) else None
        if isinstance(user_input, UserInput) and user_input.override_model is not None:
            model = user_input.override_model
            set_current_model_label(f"{model.provider_id}/{model.model_id}")
        if isinstance(user_input, UserInput):
            set_current_prompt_indicator(user_input.mode, user_input.status)
        else:
            set_current_prompt_indicator(PromptMode.AGENT, PromptStatus.DEFAULT)
        resolved_parts = await self._resolve_user_parts(user_input)
        prompt_input = await self._build_prompt_input(
            session_id=session_id,
            model=model,
            parts=resolved_parts,
            override_agent=override_agent,
            use_session_agent=override_agent is None,
        )
        request_tokens = _estimate_turn_request_tokens(resolved_parts)
        return await self._run_prompt_flow(
            session_id=session_id,
            prompt_input=prompt_input,
            interactive_keyboard=interactive_keyboard,
            processing_status="responding",
            request_tokens=request_tokens,
        )

    def _enqueue_command(self, command: str | UserInput) -> None:
        if isinstance(command, UserInput):
            payload = command
        else:
            payload = UserInput(mode=PromptMode.AGENT, command=command)
        self._command_queue.put_nowait(payload)

    async def _ensure_command_worker(self) -> None:
        if self._command_worker_task is not None and not self._command_worker_task.done():
            return
        self._command_worker_task = asyncio.create_task(self._command_worker())

    async def _stop_command_worker(self) -> None:
        if self._command_worker_task is None:
            return
        while not self._command_queue.empty():
            with suppress(asyncio.QueueEmpty):
                self._command_queue.get_nowait()
                self._command_queue.task_done()
        self._command_worker_task.cancel()
        with suppress(asyncio.CancelledError):
            await self._command_worker_task
        self._command_worker_task = None
        self._set_foreground_processing_state(False)

    async def _command_worker(self) -> None:
        while True:
            queued_command = await self._command_queue.get()
            try:
                self._set_foreground_processing_state(True, "responding")
                await self.run_command(queued_command, interactive_keyboard=True)
            except Exception as _worker_exc:
                logger.error("[TUI] _command_worker exception: {}", _worker_exc, exc_info=True)
            finally:
                self._command_queue.task_done()
                if self._command_queue.qsize() == 0:
                    self._set_foreground_processing_state(False)

    def _start_background_task(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)

        def _cleanup(t: asyncio.Task[Any]) -> None:
            self._background_tasks.discard(t)
            try:
                t.result()
            except (asyncio.CancelledError, Exception):
                pass

        task.add_done_callback(_cleanup)
        return task

    def _maybe_start_background_watch(
            self,
            session_id: str | None,
            *,
            assume_busy: bool = False,
    ) -> bool:
        sid = (session_id or "").strip()
        if not sid or sid != self._session_id:
            return False
        if self._active_command:
            self._pending_background_watch_sessions.add(sid)
            return False
        if not assume_busy:
            try:
                if SessionStatus.get(sid).type != "busy":
                    return False
            except LookupError:
                return False
        self._pending_background_watch_sessions.discard(sid)
        self._active_command = True
        self._start_background_task(self._watch_resumed_session())
        return True


def _image_parts_from_payloads(images: list[dict[str, Any]]) -> list[FilePart]:
    parts: list[FilePart] = []
    for index, payload in enumerate(images, start=1):
        media_type = str(payload.get("media_type") or "").strip().lower()
        data = str(payload.get("data") or "").strip()
        if not media_type.startswith("image/") or not data:
            continue
        extension = _IMAGE_EXTENSIONS.get(media_type, "png")
        filename = str(payload.get("filename") or f"pasted-image-{index}.{extension}")
        logger.debug(
            "shell image_payload_to_file_part index={} filename={} media_type={} url_header={}",
            index,
            filename,
            media_type,
            f"data:{media_type};base64",
        )
        parts.append(
            FilePart(
                id="",
                message_id="",
                session_id="",
                mime=media_type,
                filename=filename,
                url=f"data:{media_type};base64,{data}",
            )
        )
    return parts


async def main(session_id: str | None = None) -> None:
    shell = Shell(session_id=session_id)

    async def _run() -> None:
        await storage_db.init()
        await instance_bootstrap_foreground()
        runtime_init_task = asyncio.create_task(instance_bootstrap_background())
        shell.attach_runtime_initialization(runtime_init_task)
        await shell.run()
        if runtime_init_task.done():
            with suppress(asyncio.CancelledError, Exception):
                await runtime_init_task
        else:
            runtime_init_task.cancel()
            with suppress(asyncio.CancelledError):
                await runtime_init_task

    await Instance.provide(".", _run)


if __name__ == "__main__":
    sid = sys.argv[1] if len(sys.argv) > 1 else None
    asyncio.run(main(sid))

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
from we0_agent.core.background.cron_scheduler import CronSchedulerManager
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.permission.permission import get_permission_state, PermissionNext
from we0_agent.core.project.bootstrap import instance_bootstrap
from we0_agent.core.project.instance import Instance
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.btw import ask_btw
from we0_agent.core.session.helper.loop_helper import PromptInput
from we0_agent.core.session.helper.loop_helper import resolve_prompt_parts
from we0_agent.core.session.message import CompactionPart, FilePart, MessageModel, TextPart, UserMessage
from we0_agent.core.session.prompt import SessionPrompt
from we0_agent.core.session.session import Session
from we0_agent.core.storage import db as storage_db
from we0_agent.core.team.runtime import TeamRuntimeRecovery
from we0_agent.ui.activity_status import ActivityStatus
from we0_agent.ui.btw_panel import BtwPanel
from we0_agent.ui.console import console
from we0_agent.ui.inline_completer import CompletionItem
from we0_agent.ui.prompt import (
    build_waiting_prompt_hint,
    CustomPromptSession,
    PromptMode,
    PromptStatus,
    set_current_prompt_hint,
    UserInput,
    set_current_prompt_indicator,
    set_context_tokens,
    set_current_model_label,
    set_processing_state,
    toast,
)
from we0_agent.ui.slash import (
    ShellExit,
    SlashCommand,
    parse_slash_command_call,
    registry as shell_slash_registry,
    shell_mode_registry,
)
from we0_agent.ui.tasks_panel import TaskPanelController, build_task_snapshot
from we0_agent.ui.transcript import load_session_visible_token_total, repaint_session_transcript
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
        self._available_slash_commands: dict[str, SlashCommand] = {
            cmd.name: cmd for cmd in shell_slash_registry.list_commands()
        }
        self._pending_shell_context: PendingShellContext | None = None
        self._editor_mode: EditingMode = EditingMode.EMACS
        self._prompt_session: CustomPromptSession | None = None
        self._notification_watcher_attached: bool = False
        self._team_recovery_attempted: set[str] = set()
        self._pending_prompt_spacing: bool = False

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

    def _queue_prompt_spacing(self) -> None:
        self._pending_prompt_spacing = True

    def _flush_prompt_spacing(self) -> None:
        if not self._pending_prompt_spacing:
            return
        console.print()
        self._pending_prompt_spacing = False

    def open_tasks_panel(self) -> None:
        self._task_panel_controller.open()

    @property
    def editor_mode(self) -> EditingMode:
        return self._editor_mode

    def set_editor_mode(self, mode: EditingMode) -> EditingMode:
        self._editor_mode = mode
        if self._prompt_session is not None:
            self._prompt_session.set_editing_mode(mode)
        return self._editor_mode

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
        self._session_id = session_id
        await self._recover_team_runtime(session_id)
        if repaint:
            await repaint_session_transcript(session_id, show_welcome=True, app_name=self.name)
        await self.sync_session_context_tokens(session_id)

        try:
            model = await Session.get_last_model(session_id)
            set_current_model_label(f"{model.provider_id}/{model.model_id}")
        except Exception:
            try:
                mgr = model_card_manager
                mc = mgr.find_model(mgr.default_model, mgr.default_provider)
                set_current_model_label(f"{mc.provider_id}/{mc.id}")
            except Exception:
                set_current_model_label("")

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
        cmd_call = parse_slash_command_call(text)
        if cmd_call is None:
            return None

        name, args = cmd_call
        command = shell_slash_registry.find_command(name)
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
            return self._session_id, False
        row = await Session.create()
        self._session_id = row.id
        return row.id, True

    async def _recover_team_runtime(self, session_id: str) -> None:
        if session_id in self._team_recovery_attempted:
            return
        self._team_recovery_attempted.add(session_id)
        try:
            await TeamRuntimeRecovery.recover_for_session(session_id)
        except Exception:
            logger.exception("[TUI] failed to recover team runtime for session={}", session_id)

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

        messages = await Session.stream_messages(session_id)
        if not any(isinstance(mwp.info, UserMessage) for mwp in messages):
            console.print("[yellow]No conversation history to summarize in the current session.[/yellow]")
            return False

        mgr = model_card_manager
        mc = mgr.find_model(mgr.default_model, mgr.default_provider)
        model = MessageModel(provider_id=mc.provider_id or "", model_id=mc.id)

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
        mgr = model_card_manager
        mc = mgr.find_model(mgr.default_model, mgr.default_provider)
        model = MessageModel(provider_id=mc.provider_id or "", model_id=mc.id)
        cancel_event = asyncio.Event()

        async def _queue_live_user_message(target_session_id: str, text: str) -> None:
            # 在同一 session 内插入用户消息，不新起 loop；由当前 busy loop 在下一步消费。
            await SessionPrompt.prompt(
                await self._build_prompt_input(
                    session_id=target_session_id,
                    model=model,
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
        set_processing_state(True, processing_status, request_tokens=request_tokens)
        if interactive_keyboard:
            hint_style, hint_text = (
                self._prompt_session.waiting_hint()
                if self._prompt_session is not None
                else build_waiting_prompt_hint(PromptMode.AGENT, self._editor_mode)
            )
            set_current_prompt_hint(hint_text, style=hint_style)
        try:
            await asyncio.gather(_run_session_prompt(), view.run(), _watch_cancel())
        except Exception as e:
            console.print(f"[red]Unexpected error: {e}[/red]")
            return False
        finally:
            self._active_command = False
            set_processing_state(False)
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

        await self.sync_session_context_tokens(self._session_id)

        try:
            mgr = model_card_manager
            mc = mgr.find_model(mgr.default_model, mgr.default_provider)
            set_current_model_label(f"{mc.provider_id}/{mc.id}")
        except Exception:
            pass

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
                shell_mode_slash_commands=shell_mode_registry.list_commands(),
                editing_mode=self._editor_mode,
                session_id_provider=lambda: self._session_id,
                draft_provider=lambda: self._get_session_draft(),
                draft_setter=lambda text: self._set_session_draft(text),
                task_panel_controller=self._task_panel_controller,
        ) as prompt_session:
            self._prompt_session = prompt_session
            try:
                ctrl_c_armed_until = 0.0
                while True:
                    try:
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

                    switch_session_id = getattr(user_input, "switch_session_id", None)
                    if switch_session_id:
                        await self._switch_foreground_session(switch_session_id)
                        self._queue_prompt_spacing()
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

                    if cmd_call := parse_slash_command_call(user_input.command):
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
                        self._queue_prompt_spacing()
                        continue

                    self._enqueue_command(user_input)
                    await self._command_queue.join()
                    self._queue_prompt_spacing()
            finally:
                self._prompt_session = None
                await self._stop_command_worker()
                CronSchedulerManager.stop_all()

        return True

    async def _run_plan_command(self, command: str) -> None:
        command = command.strip()
        if not command:
            return

        session_id, _ = await self._ensure_session()
        mgr = model_card_manager
        mc = mgr.find_model(mgr.default_model, mgr.default_provider)
        model = MessageModel(provider_id=mc.provider_id or "", model_id=mc.id)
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

        if cmd_call := parse_slash_command_call(command):
            if shell_mode_registry.find_command(cmd_call[0]):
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
        if name not in self._available_slash_commands:
            console.print(
                f'[red]Unknown slash command "/{name}", type "/" for all available commands[/red]'
            )
            return

        command = shell_slash_registry.find_command(name)
        if command is None:
            self._enqueue_command(f"/{name} {args}".strip())
            await self._command_queue.join()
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

    def _attach_notification_watcher(self) -> None:
        """订阅 SessionStatus，当 session 被通知唤醒（idle→busy）且无活跃命令时，自动 attach LiveView。"""
        if self._notification_watcher_attached:
            return

        def _on_message_part_updated(msg: Any) -> None:
            payload = msg.payload
            part = getattr(payload, "part", None)
            if not isinstance(part, TextPart):
                return
            if part.session_id != self._session_id:
                return
            metadata = part.metadata or {}
            if not isinstance(metadata, dict):
                return
            if metadata.get("source") != "team_message":
                return
            return

        def _on_session_status(msg: Any) -> None:
            p = msg.payload
            if p.session_id != self._session_id:
                return
            if p.status.get("type") != "busy":
                return
            if self._active_command:
                return
            self._active_command = True
            self._start_background_task(self._watch_resumed_session())

        self._bus_unsubs.append(Bus.subscribe(BusEvents.MessagePartUpdated, _on_message_part_updated))
        self._bus_unsubs.append(Bus.subscribe(BusEvents.SessionStatus, _on_session_status))
        self._notification_watcher_attached = True

    async def _watch_resumed_session(self) -> None:
        """为空闲唤醒的 session 创建 LiveView，等待 loop 结束后取消订阅。"""
        sid = self._session_id
        if sid is None:
            return
        self._active_command = True
        cancel_event = asyncio.Event()
        view = LiveView(
            session_id=sid,
            cancel_event=cancel_event,
            interactive_keyboard=False,
            streaming_updates=False,
            draft_provider=lambda: self._get_session_draft(sid),
            draft_setter=lambda text: self._set_session_draft(text, session_id=sid),
            show_thinking_footer=False,
        )
        try:
            await view.run()
        finally:
            self._active_command = False

    async def run_command(self, user_input: str | UserInput, *, interactive_keyboard: bool = True) -> bool:
        logger.info("[TUI] run_command called with input={}",
                    user_input if isinstance(user_input, str) else getattr(user_input, 'command', '?'))
        session_id, _ = await self._ensure_session()

        mgr = model_card_manager
        mc = mgr.find_model(mgr.default_model, mgr.default_provider)
        set_current_model_label(f"{mc.provider_id}/{mc.id}")
        model = MessageModel(provider_id=mc.provider_id or "", model_id=mc.id)
        override_agent = user_input.override_agent if isinstance(user_input, UserInput) else None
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
        set_processing_state(False)

    async def _command_worker(self) -> None:
        while True:
            queued_command = await self._command_queue.get()
            try:
                set_processing_state(True, "responding")
                await self.run_command(queued_command, interactive_keyboard=True)
            except Exception as _worker_exc:
                logger.error("[TUI] _command_worker exception: {}", _worker_exc, exc_info=True)
            finally:
                self._command_queue.task_done()
                if self._command_queue.qsize() == 0:
                    set_processing_state(False)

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
        get_permission_state()["approved"].extend(
            PermissionNext.from_config({
                Constants.PermissionNames.ALL: "allow",
                Constants.PermissionNames.WRITE: "ask",
                Constants.PermissionNames.EDIT: "ask",
            })
        )
        await shell.run()

    await Instance.provide(".", _run, init=instance_bootstrap)


if __name__ == "__main__":
    sid = sys.argv[1] if len(sys.argv) > 1 else None
    asyncio.run(main(sid))

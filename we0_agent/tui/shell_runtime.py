from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from loguru import logger

from we0_agent.common.constants.constants import AgentMode, ChannelSource, Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.background.cron_scheduler import CronSchedulerManager
from we0_agent.core.commands import (
    CommandRegistry,
    CommandSpec,
    CommandSurface,
    CommandTemplateRenderer,
    ModelReferenceParser,
)
from we0_agent.core.memory.dream_runner import DreamRunner
from we0_agent.core.memory.session_gate import AutoMemorySessionGate
from we0_agent.core.project.instance import Instance
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.foreground_session import foreground_session_store
from we0_agent.core.session.helper.loop_helper import PromptInput, extract_markers, resolve_prompt_parts
from we0_agent.core.session.message import (
    AssistantMessage,
    FilePart,
    MessageModel,
    TextPart,
)
from we0_agent.core.session.session import Session
from we0_agent.core.session.prompt_registry import prompts
from we0_agent.core.skills.skills_scanner import skill_scanner
from we0_agent.core.storage.cron_storage import CronStorageState
from we0_agent.core.team.runtime import TeamRuntimeRecovery
from we0_agent.core.utils.markdown_frontmatter import MarkdownFrontmatterParser
from we0_agent.tui.prompt import (
    PromptMode,
    PromptStatus,
    UserInput,
    get_current_prompt_indicator,
    set_current_model_label,
    set_thinking_stream_enabled,
)
from we0_agent.tui.slash import ShellExit, SlashCommand
from we0_agent.tui.transcript_support import load_session_visible_token_total

_IMAGE_EXTENSIONS = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
}
_PLAN_EXIT_REMINDER = (
    "<system-reminder>"
    "Plan mode has been exited by the user. Continue outside planning mode and do not assume a plan "
    "was created unless one already exists in the session."
    "</system-reminder>"
)
_INIT_PROJECT_PROMPT = str(prompts.get(Constants.PromptKeys.SLASH_INIT_PROJECT) or "")

FollowUpDispatcher = Callable[[UserInput], Awaitable[None]]
ManualCompactionHandler = Callable[[str], Awaitable[str | None]]


@dataclass(slots=True)
class PendingShellContext:
    command: str
    stdout: str
    stderr: str
    exit_code: int
    inject: bool = True


class _QueuedCommandQueueMutator:
    @staticmethod
    def replace(
        queue: asyncio.Queue[UserInput],
        items: list[UserInput],
        *,
        removed_count: int,
    ) -> None:
        raw_queue = cast(Any, queue)
        raw_queue._queue.clear()
        raw_queue._queue.extend(items)
        if removed_count <= 0:
            return
        raw_queue._unfinished_tasks = max(0, raw_queue._unfinished_tasks - removed_count)
        if raw_queue._unfinished_tasks == 0:
            raw_queue._finished.set()


class Shell:
    def __init__(
            self,
            *,
            name: str = "we0",
            welcome_info: list[Any] | None = None,
            session_id: str | None = None,
    ) -> None:
        self.name = name
        self._welcome_info = list(welcome_info or [])
        self._session_id = session_id
        self._command_queue: asyncio.Queue[UserInput] = asyncio.Queue()
        self._command_worker_task: asyncio.Task[None] | None = None
        self._agent_command_specs: dict[str, CommandSpec] = {}
        self._agent_command_map: dict[str, CommandSpec] = {}
        self._shell_command_specs: dict[str, CommandSpec] = {}
        self._shell_command_map: dict[str, CommandSpec] = {}
        self._available_slash_commands: dict[str, SlashCommand] = {}
        self._available_shell_slash_commands: dict[str, SlashCommand] = {}
        self._available_skill_commands: dict[str, Any] = {}
        self._pending_shell_context: PendingShellContext | None = None

        self._notification_watcher_attached: bool = False
        self._team_recovery_attempted: set[str] = set()
        self._cron_recovery_attempted: set[str] = set()
        self._initial_auto_dream_attempted: set[str] = set()
        self._runtime_init_task: asyncio.Task[None] | None = None
        self._runtime_init_error: str | None = None
        self._follow_up_dispatcher: FollowUpDispatcher | None = None
        self._manual_compaction_handler: ManualCompactionHandler | None = None
        self._refresh_slash_commands()

    @property
    def session_id(self) -> str | None:
        return self._session_id

    @property
    def available_slash_commands(self) -> dict[str, SlashCommand]:
        return self._available_slash_commands

    @property
    def available_shell_slash_commands(self) -> dict[str, SlashCommand]:
        return self._available_shell_slash_commands

    @property
    def available_skill_commands(self) -> dict[str, Any]:
        return self._available_skill_commands

    @property
    def agent_command_map(self) -> dict[str, CommandSpec]:
        return self._agent_command_map

    @property
    def shell_command_map(self) -> dict[str, CommandSpec]:
        return self._shell_command_map

    @property
    def pending_shell_context(self) -> PendingShellContext | None:
        return self._pending_shell_context

    @pending_shell_context.setter
    def pending_shell_context(self, value: PendingShellContext | None) -> None:
        self._pending_shell_context = value

    def set_follow_up_dispatcher(self, dispatcher: FollowUpDispatcher | None) -> None:
        self._follow_up_dispatcher = dispatcher

    def set_manual_compaction_handler(self, handler: ManualCompactionHandler | None) -> None:
        self._manual_compaction_handler = handler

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
            logger.error("[TUI] runtime initialization failed: {}", self._runtime_init_error, exc_info=True)
            return False
        return True

    async def await_runtime_initialization(self) -> bool:
        return await self._await_runtime_initialization()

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

    async def session_has_pending_followup(self, session_id: str) -> bool:
        return await self._session_has_pending_followup(session_id)

    def _command_root(self) -> str:
        try:
            return str(Path(Instance.directory()).resolve())
        except LookupError:
            return str(Path.cwd().resolve())

    def command_root(self) -> str:
        return self._command_root()

    def _default_model(self) -> MessageModel:
        project_root = self._command_root()
        mgr = model_card_manager
        try:
            provider_id = mgr.default_provider_for_project(project_root)
            model_id = mgr.default_model_for_project(project_root)
            model_card = mgr.find_model(
                model_id,
                provider_id,
                project_root=project_root,
            )
            return MessageModel(provider_id=model_card.provider_id or "", model_id=model_card.id)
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

    async def session_model_or_default(self, session_id: str) -> MessageModel:
        return await self._session_model_or_default(session_id)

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
            skill.name: skill for skill in skill_scanner.skills
        }
        for skill in skill_scanner.skills:
            if skill.name not in self._available_slash_commands:
                self._available_slash_commands[skill.name] = SlashCommand(
                    name=skill.name,
                    description=skill.description,
                    func=lambda *_args, **_kwargs: None,
                )

    def refresh_slash_commands(self) -> None:
        self._refresh_slash_commands()

    async def sync_session_context_tokens(self, session_id: str | None = None) -> int:
        sid = session_id or self._session_id
        if not sid:
            return 0
        try:
            return await load_session_visible_token_total(sid)
        except LookupError:
            return 0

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

    async def _switch_foreground_session(self, session_id: str, *, repaint: bool = True) -> None:
        del repaint
        if not session_id:
            return
        previous_session_id = self._session_id
        self._session_id = session_id
        if previous_session_id and previous_session_id != session_id:
            foreground_session_store.clear(previous_session_id)
        foreground_session_store.set(session_id)
        await self._recover_team_runtime(session_id)
        await self._restore_session_cron_runtime(session_id)
        await self.sync_session_context_tokens(session_id)
        await self._sync_session_runtime_preferences(session_id)
        self._schedule_initial_auto_dream_check(session_id)

    async def switch_foreground_session(self, session_id: str, *, repaint: bool) -> bool | None:
        return await self._switch_foreground_session(session_id, repaint=repaint)

    async def _ensure_session(self) -> tuple[str, bool]:
        if self._session_id is not None:
            await self._recover_team_runtime(self._session_id)
            await self._restore_session_cron_runtime(self._session_id)
            await self._sync_session_runtime_preferences(self._session_id)
            self._schedule_initial_auto_dream_check(self._session_id)
            return self._session_id, False
        row = await Session.create()
        self._session_id = row.id
        await self._sync_session_runtime_preferences(row.id)
        self._schedule_initial_auto_dream_check(row.id)
        return row.id, True

    async def ensure_session(self) -> tuple[str, bool]:
        return await self._ensure_session()

    async def _rename_current_session(self, name: str) -> str:
        normalized_name = Session.normalize_name_text(name)
        if not normalized_name:
            raise ValueError("Session name cannot be empty.")
        session_id = (self._session_id or "").strip()
        if not session_id:
            raise RuntimeError("No active session to rename.")
        resolved_name = await Session.set_name(session_id, normalized_name)
        if not resolved_name:
            raise RuntimeError("Failed to update session name.")
        return resolved_name

    async def rename_current_session(self, name: str) -> str:
        return await self._rename_current_session(name)

    async def _sync_session_runtime_preferences(self, session_id: str | None = None) -> None:
        sid = session_id or self._session_id
        if sid:
            try:
                config = await Session.get_config(sid)
                set_current_model_label(f"{config.model.provider_id}/{config.model.model_id}")
                set_thinking_stream_enabled(config.thinking_enabled)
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
        except Exception:
            set_current_model_label("")
            set_thinking_stream_enabled(False)

    async def sync_session_runtime_preferences(self, session_id: str | None = None) -> None:
        await self._sync_session_runtime_preferences(session_id)

    def _schedule_initial_auto_dream_check(self, session_id: str | None) -> None:
        sid = (session_id or "").strip()
        if not sid or sid in self._initial_auto_dream_attempted:
            return
        self._initial_auto_dream_attempted.add(sid)
        loop = asyncio.get_running_loop()
        loop.create_task(self._run_initial_auto_dream_check(sid))

    async def _run_initial_auto_dream_check(self, session_id: str) -> None:
        project_root = self._command_root()
        memory_settings = SettingsStore.current(project_root).code.memory
        if not memory_settings.enabled or not memory_settings.auto_dream:
            return
        row = await Session.get(session_id)
        if not AutoMemorySessionGate.is_enabled(session_id, row):
            return
        runner = DreamRunner()
        await runner.check_and_run(
            session_id,
            Constants.PathConstants.project_namespace_dir("memory").as_posix(),
            Constants.PathConstants.project_sessions_dir().as_posix(),
            auto_dream_enabled=memory_settings.auto_dream,
            min_hours=memory_settings.dream_min_hours,
            min_sessions=memory_settings.dream_min_sessions,
        )

    async def _build_prompt_input(
            self,
            *,
            session_id: str,
            model: MessageModel,
            parts: list[Any],
            no_reply: bool = False,
            override_agent: str | None = None,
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

    async def build_prompt_input(
            self,
            *,
            session_id: str,
            model: Any,
            parts: list[Any],
            override_agent: str | None = None,
            use_session_agent: bool = True,
    ) -> Any:
        return await self._build_prompt_input(
            session_id=session_id,
            model=model,
            parts=parts,
            override_agent=override_agent,
            use_session_agent=use_session_agent,
        )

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
            synthetic=True,
        )

    async def _resolve_user_parts(self, user_input: UserInput | str) -> list[Any]:
        if isinstance(user_input, UserInput):
            command = user_input.expanded_command()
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
        parts.extend(await resolve_prompt_parts(command, session_id=self._session_id))
        return parts

    async def resolve_user_parts(self, payload: UserInput) -> list[Any]:
        return await self._resolve_user_parts(payload)

    def _enqueue_command(self, command: str | UserInput) -> None:
        if isinstance(command, UserInput):
            payload = command
        else:
            payload = UserInput(mode=PromptMode.AGENT, command=command)
        self._command_queue.put_nowait(payload)

    def enqueue_command(self, payload: UserInput) -> None:
        self._enqueue_command(payload)

    def queued_items(self) -> list[Any]:
        return list(cast(Any, self._command_queue)._queue)

    def queue_get_nowait(self) -> Any:
        return self._command_queue.get_nowait()

    def queue_peek(self) -> Any:
        queue = cast(Any, self._command_queue)
        if not queue._queue:
            raise asyncio.QueueEmpty
        return queue._queue[0]

    def replace_queued_items(
        self,
        items: list[UserInput],
        *,
        removed_count: int,
    ) -> None:
        _QueuedCommandQueueMutator.replace(
            self._command_queue,
            items,
            removed_count=removed_count,
        )

    def queue_task_done(self, count: int = 1) -> None:
        for _ in range(max(count, 0)):
            self._command_queue.task_done()

    async def _stop_command_worker(self) -> None:
        if self._command_worker_task is not None:
            self._command_worker_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._command_worker_task
            self._command_worker_task = None
        while not self._command_queue.empty():
            with suppress(asyncio.QueueEmpty):
                self._command_queue.get_nowait()
                self._command_queue.task_done()

    async def stop_command_worker(self) -> None:
        await self._stop_command_worker()

    async def _ensure_command_worker(self) -> None:
        return

    def _attach_notification_watcher(self) -> None:
        return

    async def _run_slash_command(self, name: str, args: str) -> str | None:
        self._refresh_slash_commands()
        command_spec = self._agent_command_map.get(name) or self._shell_command_map.get(name)
        if command_spec is not None and command_spec.kind == "markdown":
            rendered = await CommandTemplateRenderer.render(
                command_spec,
                args,
                cwd=self._command_root(),
            )
            if self._follow_up_dispatcher is None:
                return f'"/{name}" is unavailable until the runtime dispatcher is attached.'
            _mode, status = get_current_prompt_indicator()
            await self._follow_up_dispatcher(UserInput(
                mode=PromptMode.AGENT,
                command=rendered,
                status=status,
                override_agent=command_spec.agent,
                override_model=ModelReferenceParser.parse(command_spec.model),
            ))
            return None
        if name in self._available_skill_commands:
            return await self._run_skill_command(name, args)
        return await self._run_builtin_slash(name, args)

    async def run_slash_command(self, name: str, arguments: str) -> str | None:
        return await self._run_slash_command(name, arguments)

    async def _run_builtin_slash(self, name: str, args: str) -> str | None:
        raw = args.strip()
        if name in {"exit", "quit"}:
            raise ShellExit()
        if name == "new":
            row = await Session.create()
            self._session_id = row.id
            await self.sync_session_context_tokens(row.id)
            await self._sync_session_runtime_preferences(row.id)
            return None if not raw else "/new does not take arguments"
        if name == "resume":
            if not raw:
                return "Use /resume from the main agent prompt to open the session picker."
            resolution = await Session.resolve_reference(
                raw,
                project_id=Instance.project().id,
            )
            if resolution.info is None:
                return resolution.error or f"Session not found: {raw}"
            await self._switch_foreground_session(resolution.info.id, repaint=False)
            return None
        if name == "rename":
            if not raw:
                return "Usage: /rename <name>"
            try:
                normalized_name = await self._rename_current_session(raw)
            except (RuntimeError, ValueError) as exc:
                return str(exc)
            return f'Set session name to "{normalized_name}"'
        if name == "compact":
            if self._manual_compaction_handler is None:
                return '"/compact" is unavailable until the runtime compaction handler is attached.'
            return await self._manual_compaction_handler(raw)
        if name == "init":
            if self._follow_up_dispatcher is None:
                return '"/init" is unavailable until the runtime dispatcher is attached.'
            prompt = _INIT_PROJECT_PROMPT
            if raw:
                prompt = f"{prompt}\n\nAdditional context from the user:\n{raw}"
            _mode, status = get_current_prompt_indicator()
            system_reminders: list[str] = []
            if status == PromptStatus.PLAN:
                system_reminders.append(_PLAN_EXIT_REMINDER)
                status = PromptStatus.DEFAULT
            await self._follow_up_dispatcher(UserInput(
                mode=PromptMode.AGENT,
                command=prompt,
                status=status,
                override_agent="build",
                system_reminders=system_reminders,
            ))
            return None
        if name == "help":
            available = ", ".join(
                f"/{command.name}"
                for command in sorted(self._available_slash_commands.values(), key=lambda item: item.name)
            )
            return available or "No slash commands available."
        if name in {"model", "tasks", "mcp", "provider", "config", "theme", "btw", "rewind", "status"}:
            return f'"/{name}" is handled by the fullscreen REPL UI owner.'
        return f'Unknown slash command "/{name}"'

    async def _run_skill_command(self, name: str, arguments: str) -> str | None:
        skill_card = await skill_scanner.resolve_skill(name)
        if skill_card is None:
            available = [skill.name for skill in await skill_scanner.list_skills()]
            options = ", ".join(available) if available else "(none)"
            return f'Unknown skill "${name}". Available: {options}'
        if self._follow_up_dispatcher is None:
            return f'"${name}" is unavailable until the runtime dispatcher is attached.'
        content = Path(skill_card.location).read_text(encoding="utf-8")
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
        await self._follow_up_dispatcher(UserInput(
            mode=PromptMode.AGENT,
            command=rendered,
            status=status,
        ))
        return None

    async def run_skill_command(self, name: str, arguments: str) -> str | None:
        return await self._run_skill_command(name, arguments)


def _image_parts_from_payloads(images: list[dict[str, Any]]) -> list[FilePart]:
    parts: list[FilePart] = []
    for index, payload in enumerate(images, start=1):
        media_type = str(payload.get("media_type") or "").strip().lower()
        data = str(payload.get("data") or "").strip()
        if not media_type.startswith("image/") or not data:
            continue
        image_id = int(payload.get("id") or 0)
        extension = _IMAGE_EXTENSIONS.get(media_type, "png")
        fallback_index = image_id if image_id > 0 else index
        filename = str(payload.get("filename") or f"pasted-image-{fallback_index}.{extension}")
        parts.append(FilePart(
            id="",
            message_id="",
            session_id="",
            mime=media_type,
            filename=filename,
            display_ref_id=image_id if image_id > 0 else None,
            url=f"data:{media_type};base64,{data}",
        ))
    return parts


__all__ = [
    "PendingShellContext",
    "Shell",
]

from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from dataclasses import dataclass, field, replace
from html import escape
from typing import Any, cast

from loguru import logger

from we0_agent.core.commands import (
    CommandSpec,
    CommandTemplateRenderer,
    ModelReferenceParser,
)
from we0_agent.core.background.task_notification_codec import TaskNotificationCodec
from we0_agent.core.team.dispatcher import team_message_dispatcher
from we0_agent.core.log.log import current_log_file
from we0_agent.common.domain.entities.permission import PermissionRequest, Reply
from we0_agent.common.domain.entities.bus_message import SessionRevert
from we0_agent.common.domain.entities.question import QuestionAskedPayload
from we0_agent.common.domain.entities.loop_input import LoopInput
from we0_agent.core.permission.permission import PermissionNext, get_permission_state
from we0_agent.core.permission.permission_scope import PermissionScopeResolver
from we0_agent.core.project.bootstrap import (
    instance_bootstrap_background,
    instance_bootstrap_foreground,
)
from we0_agent.core.project.instance import Instance
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.question.question import Question
from we0_agent.core.session.foreground_session import foreground_session_store
from we0_agent.core.session.compaction import ManualCompactionGate
from we0_agent.core.session.helper.loop_helper import create_user_message
from we0_agent.core.session.message import CompactionPart, MessageModel, UserMessage
from we0_agent.core.session.message import TextPart, TimeStart
from we0_agent.core.session.btw import BtwResult, ask_btw
from we0_agent.core.session.task import TaskSession
from we0_agent.core.skills.skills_scanner import skill_scanner
from we0_agent.core.session.prompt import SessionPrompt
from we0_agent.core.session.session import Session, SessionHistoryStats
from we0_agent.core.session.status import SessionStatus
from we0_agent.core.storage import db as storage_db
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.team.teammate_manager import teammate_manager
from we0_agent.tui.backend import CommandPaletteEntry, ModelPickerEntry
from we0_agent.tui.components.sidebar import TaskSidebarFormatter
from we0_agent.tui.components.transcript_lines import build_transcript_blocks, build_transcript_text
from we0_agent.tui.clipboard import ImagePayload
from we0_agent.tui.models import (
    EditableQueuedUserInputRecall,
    PendingTeammateNotice,
    PendingImageAttachment,
    PendingPastedTextAttachment,
    PermissionModeLabel,
    QueuedCommandPreview,
    SessionTaskPreviewItem,
    TranscriptBlock,
)
from we0_agent.tui.pasted_text_refs import PastedTextReferenceCodec
from we0_agent.tui.prompt import (
    PromptMode,
    PromptStatus,
    SlashCommandLike,
    UserInput,
    prompt_status_runtime_permissions,
    set_current_model_label,
)
from we0_agent.tui.slash import parse_slash_command_call, registry as shell_slash_registry
from we0_agent.tui.shell_runtime import PendingShellContext, Shell
from we0_agent.tui.tasks.models import TaskItem, TaskSnapshot
from we0_agent.tui.tasks_panel import build_task_snapshot
from we0_agent.tui.transcript_support import load_session_visible_token_total
from we0_agent.core.utils.markdown_frontmatter import MarkdownFrontmatterParser
import aiofiles


@dataclass(slots=True)
class BackendSnapshot:
    session_id: str | None
    session_title: str
    model_label: str
    busy: bool
    status_label: str
    transcript: str
    context_tokens: int
    tasks: str
    task_count: int
    queued_command_count: int
    pending_permission_count: int
    pending_question_count: int
    pending_permission: PermissionRequest | None
    pending_question: QuestionAskedPayload | None
    log_path: str = ""
    permission_mode: PermissionModeLabel = "ask"
    transcript_blocks: list[TranscriptBlock] = field(default_factory=list)
    pending_permissions: list[PermissionRequest] = field(default_factory=list)
    pending_questions: list[QuestionAskedPayload] = field(default_factory=list)
    task_snapshot: TaskSnapshot | None = None
    session_tasks: tuple[SessionTaskPreviewItem, ...] = ()
    pending_teammate_notices: tuple[PendingTeammateNotice, ...] = ()
    teammate_parent_session_available: bool = False
    viewed_transcript_session_id: str | None = None
    viewed_team_mode: str = ""
    last_user_agent: str | None = None


@dataclass(slots=True, frozen=True)
class _PassiveWaitState:
    origin_session_id: str = ""
    owner_name: str = ""
    team_name: str = ""
    message: str = ""
    kind: str = ""
    tool_name: str = ""
    action_text: str = ""


class _SessionTaskPreviewBuilder:
    @staticmethod
    async def build(session_id: str | None) -> tuple[SessionTaskPreviewItem, ...]:
        if not session_id:
            return ()
        list_id = TaskSession.list_id_for_session(session_id)
        try:
            tasks = await TaskSession.list_all(list_id)
        except Exception:
            logger.exception("[tui] failed to load session task list for spinner")
            return ()
        if not tasks:
            return ()
        unresolved_ids = {
            task.id
            for task in tasks
            if task.status != "completed"
        }
        items = [
            SessionTaskPreviewItem(
                id=task.id,
                subject=task.subject.strip() or f"Task #{task.id}",
                active_form=(task.active_form or "").strip(),
                status=task.status,
                blocked_by=tuple(
                    sorted(
                        (
                            blocked_id
                            for blocked_id in task.blocked_by
                            if blocked_id in unresolved_ids
                        ),
                        key=_SessionTaskPreviewBuilder._task_id_key,
                    )
                ),
                owner=(task.owner or "").strip() or None,
            )
            for task in tasks
            if task.status != "deleted"
        ]
        items.sort(key=lambda item: _SessionTaskPreviewBuilder._task_id_key(item.id))
        return tuple(items)

    @staticmethod
    def _task_id_key(value: str) -> tuple[int, str]:
        try:
            return int(value), value
        except (TypeError, ValueError):
            return 10 ** 9, value


@dataclass(slots=True, frozen=True)
class _TranscriptSnapshotCache:
    key: tuple[object, ...]
    transcript: str
    transcript_blocks: list[TranscriptBlock]


class _TaskSnapshotInterruptAdapter:
    @staticmethod
    def active_only(snapshot: TaskSnapshot) -> TaskSnapshot:
        return TaskSnapshot(
            shells=tuple(item for item in snapshot.shells if item.status == "running"),
            agents=tuple(
                item
                for item in snapshot.agents
                if item.status == "running" and not _TaskSnapshotInterruptAdapter._is_hidden_teammate_item(item)
            ),
        )

    @staticmethod
    def apply(
            snapshot: TaskSnapshot,
            *,
            pending_permissions: list[PermissionRequest],
            pending_questions: list[QuestionAskedPayload],
    ) -> TaskSnapshot:
        passive_waits = _TaskSnapshotInterruptAdapter._build_passive_waits(
            pending_permissions=pending_permissions,
            pending_questions=pending_questions,
        )
        if not passive_waits:
            return snapshot

        return TaskSnapshot(
            shells=tuple(
                _TaskSnapshotInterruptAdapter._apply_to_item(item, passive_waits)
                for item in snapshot.shells
            ),
            agents=tuple(
                _TaskSnapshotInterruptAdapter._apply_to_item(item, passive_waits)
                for item in snapshot.agents
            ),
        )

    @staticmethod
    def _apply_to_item(
            item: TaskItem,
            passive_waits: tuple[_PassiveWaitState, ...],
    ) -> TaskItem:
        if item.kind != "agent" or item.status != "running":
            return item

        wait = _TaskSnapshotInterruptAdapter._passive_wait_for_item(
            item=item,
            passive_waits=passive_waits,
        )
        if wait is None or not wait.message:
            if (
                not item.passive_wait_message
                and not item.passive_wait_kind
                and not item.passive_wait_tool_name
                and not item.passive_wait_action_text
            ):
                return item
            return replace(
                item,
                passive_wait_message="",
                passive_wait_kind="",
                passive_wait_tool_name="",
                passive_wait_action_text="",
            )
        if (
            item.passive_wait_message == wait.message
            and item.passive_wait_kind == wait.kind
            and item.passive_wait_tool_name == wait.tool_name
            and item.passive_wait_action_text == wait.action_text
        ):
            return item
        return replace(
            item,
            passive_wait_message=wait.message,
            passive_wait_kind=wait.kind,
            passive_wait_tool_name=wait.tool_name,
            passive_wait_action_text=wait.action_text,
        )

    @staticmethod
    def _passive_wait_for_item(
            *,
            item: TaskItem,
            passive_waits: tuple[_PassiveWaitState, ...],
    ) -> _PassiveWaitState | None:
        item_session_id = item.session_id.strip()
        item_owner = item.owner_name.strip()
        item_team = item.team_name.strip()
        for wait in passive_waits:
            if item_session_id and wait.origin_session_id and item_session_id == wait.origin_session_id:
                return wait
            if not item_owner or item_owner != wait.owner_name:
                continue
            if wait.team_name and item_team and item_team != wait.team_name:
                continue
            return wait
        return None

    @staticmethod
    def _build_passive_waits(
            *,
            pending_permissions: list[PermissionRequest],
            pending_questions: list[QuestionAskedPayload],
    ) -> tuple[_PassiveWaitState, ...]:
        waits: list[_PassiveWaitState] = []
        waits.extend(
            _TaskSnapshotInterruptAdapter._permission_passive_wait(request)
            for request in pending_permissions
        )
        waits.extend(
            _TaskSnapshotInterruptAdapter._question_passive_wait(payload)
            for payload in pending_questions
        )
        return tuple(wait for wait in waits if wait.message)

    @staticmethod
    def _permission_passive_wait(request: PermissionRequest) -> _PassiveWaitState:
        owner_name = _TaskSnapshotInterruptAdapter._metadata_text(
            request.metadata,
            "requesting_agent_name",
        )
        team_name = _TaskSnapshotInterruptAdapter._metadata_text(
            request.metadata,
            "team_name",
        )
        origin_session_id = _TaskSnapshotInterruptAdapter._origin_session_id(
            request.metadata,
            request.session_id,
        )
        scope_session_id = PermissionScopeResolver.scope_session_id_from_metadata(
            request.metadata,
            request.session_id,
        )
        if not owner_name and origin_session_id == scope_session_id:
            return _PassiveWaitState()

        tool_name = request.permission.replace("_", " ").strip()
        action_text = (request.message or "").strip()
        detail = action_text or tool_name
        message = "Waiting for team lead approval"
        if detail:
            message = f"{message} · {detail}"
        return _PassiveWaitState(
            origin_session_id=origin_session_id,
            owner_name=owner_name,
            team_name=team_name,
            message=message,
            kind="permission",
            tool_name=tool_name,
            action_text=action_text,
        )

    @staticmethod
    def _question_passive_wait(payload: QuestionAskedPayload) -> _PassiveWaitState:
        owner_name = _TaskSnapshotInterruptAdapter._metadata_text(
            payload.metadata,
            "requesting_agent_name",
        )
        team_name = _TaskSnapshotInterruptAdapter._metadata_text(
            payload.metadata,
            "team_name",
        )
        origin_session_id = _TaskSnapshotInterruptAdapter._origin_session_id(
            payload.metadata,
            payload.session_id,
        )
        scope_session_id = PermissionScopeResolver.scope_session_id_from_metadata(
            payload.metadata,
            payload.session_id,
        )
        if not owner_name and origin_session_id == scope_session_id:
            return _PassiveWaitState()

        first = payload.questions[0] if payload.questions else None
        plan_request_kind = _TaskSnapshotInterruptAdapter._metadata_text(
            payload.metadata,
            "plan_request_kind",
        )
        detail = ""
        if first is not None:
            detail = (first.header or first.question or "").strip()
        if plan_request_kind == "teammate_plan_approval":
            message = "Waiting for team lead to review and approve"
        else:
            message = "Waiting for team lead response"
        if detail:
            message = f"{message} · {detail}"
        return _PassiveWaitState(
            origin_session_id=origin_session_id,
            owner_name=owner_name,
            team_name=team_name,
            message=message,
            kind="approval" if plan_request_kind == "teammate_plan_approval" else "question",
            action_text=detail,
        )

    @staticmethod
    def _origin_session_id(metadata: dict[str, Any], fallback_session_id: str) -> str:
        value = metadata.get(PermissionScopeResolver.ORIGIN_SESSION_ID_KEY)
        if isinstance(value, str) and value.strip():
            return value.strip()
        return fallback_session_id.strip()

    @staticmethod
    def _is_hidden_teammate_item(item: TaskItem) -> bool:
        if item.kind != "agent":
            return False
        session_id = item.session_id.strip()
        if session_id and teammate_manager.is_hidden_session(session_id):
            return True
        team_name = item.team_name.strip()
        owner_name = item.owner_name.strip().lstrip("@")
        if team_name and owner_name:
            return teammate_manager.is_hidden_identity(team_name, owner_name)
        return False

    @staticmethod
    def _metadata_text(metadata: dict[str, Any], key: str) -> str:
        value = metadata.get(key)
        if isinstance(value, str):
            return value.strip()
        return ""


class QueuedCommandPreviewFormatter:
    _MAX_VISIBLE_TASK_NOTIFICATIONS = 3
    _PREVIEW_WIDTH = 80

    @staticmethod
    def build(items: list[UserInput], *, limit: int) -> list[QueuedCommandPreview]:
        regular_items, task_notifications = QueuedCommandPreviewFormatter._partition_items(items)
        processed = regular_items + QueuedCommandPreviewFormatter._collapse_task_notifications(
            task_notifications
        )
        if len(processed) <= limit:
            return processed
        if limit <= 0:
            return []
        if limit == 1:
            return [
                QueuedCommandPreview(
                    label=f"+{len(processed)} more queued",
                    kind="summary",
                )
            ]
        visible = processed[: limit - 1]
        hidden = len(processed) - len(visible)
        visible.append(QueuedCommandPreview(label=f"+{hidden} more queued", kind="summary"))
        return visible

    @staticmethod
    def visible_count(items: list[UserInput]) -> int:
        regular_items, task_notifications = QueuedCommandPreviewFormatter._partition_items(items)
        return len(regular_items) + len(task_notifications)

    @staticmethod
    def _partition_items(
            items: list[UserInput],
    ) -> tuple[list[QueuedCommandPreview], list[QueuedCommandPreview]]:
        regular_items: list[QueuedCommandPreview] = []
        task_notifications: list[QueuedCommandPreview] = []
        for item in items:
            text = item.command.strip()
            if not text or QueuedCommandPreviewFormatter._is_idle_notification(text):
                continue
            if QueuedCommandPreviewFormatter._is_task_notification(text):
                task_notifications.append(
                    QueuedCommandPreviewFormatter._task_notification_preview(text)
                )
                continue
            regular_items.append(
                QueuedCommandPreview(
                    label=QueuedCommandPreviewFormatter._single_line_preview(text),
                    kind="shell" if item.mode == PromptMode.SHELL else "agent",
                )
            )
        return regular_items, task_notifications

    @staticmethod
    def _is_idle_notification(text: str) -> bool:
        try:
            parsed = json.loads(text)
        except Exception:
            return False
        return isinstance(parsed, dict) and str(parsed.get("type") or "").strip() == "idle_notification"

    @staticmethod
    def _is_task_notification(text: str) -> bool:
        return TaskNotificationCodec.parse(text) is not None

    @staticmethod
    def _task_notification_preview(text: str) -> QueuedCommandPreview:
        snapshot = TaskNotificationCodec.parse(text)
        if snapshot is None:
            return QueuedCommandPreview(
                label=QueuedCommandPreviewFormatter._single_line_preview(text),
                kind="task_notification",
            )
        return QueuedCommandPreview(
            label=QueuedCommandPreviewFormatter._single_line_preview(
                snapshot.summary or snapshot.description or "Task update"
            ),
            kind="task_notification",
            status=snapshot.status,
        )

    @staticmethod
    def _collapse_task_notifications(
            previews: list[QueuedCommandPreview],
    ) -> list[QueuedCommandPreview]:
        if len(previews) <= QueuedCommandPreviewFormatter._MAX_VISIBLE_TASK_NOTIFICATIONS:
            return previews
        visible = previews[:QueuedCommandPreviewFormatter._MAX_VISIBLE_TASK_NOTIFICATIONS - 1]
        overflow = len(previews) - len(visible)
        visible.append(
            QueuedCommandPreview(
                label=f"+{overflow} more tasks completed",
                kind="task_notification",
                status="completed",
            )
        )
        return visible

    @staticmethod
    def _single_line_preview(text: str) -> str:
        line = ""
        for raw_line in text.splitlines():
            stripped = raw_line.strip()
            if stripped:
                line = stripped
                break
        if not line:
            line = text.strip()
        if len(line) <= QueuedCommandPreviewFormatter._PREVIEW_WIDTH:
            return line
        return f"{line[:QueuedCommandPreviewFormatter._PREVIEW_WIDTH - 1]}…"


class EditableQueuedUserInputRecallBuilder:
    @staticmethod
    def pop_all(
        items: list[UserInput],
        *,
        current_text: str,
        current_cursor_offset: int,
    ) -> tuple[EditableQueuedUserInputRecall | None, list[UserInput], int]:
        editable: list[UserInput] = []
        non_editable: list[UserInput] = []
        for item in items:
            if EditableQueuedUserInputRecallBuilder._is_editable(item):
                editable.append(item)
            else:
                non_editable.append(item)
        if not editable:
            return None, items, 0

        queued_texts = [
            item.command
            for item in editable
            if item.command
        ]
        merged_text = "\n".join(
            part
            for part in (*queued_texts, current_text)
            if part
        )
        clamped_cursor = max(0, min(current_cursor_offset, len(current_text)))
        prefix = "\n".join(part for part in queued_texts if part)
        cursor_offset = clamped_cursor
        if prefix:
            cursor_offset += len(prefix)
            if current_text:
                cursor_offset += 1
        images = tuple(
            EditableQueuedUserInputRecallBuilder._restore_images(editable)
        )
        pasted_texts = tuple(
            EditableQueuedUserInputRecallBuilder._restore_pasted_texts(editable)
        )
        return (
            EditableQueuedUserInputRecall(
                text=merged_text,
                cursor_offset=min(cursor_offset, len(merged_text)),
                images=images,
                pasted_texts=pasted_texts,
            ),
            non_editable,
            len(editable),
        )

    @staticmethod
    def _is_editable(item: UserInput) -> bool:
        if item.mode != PromptMode.AGENT:
            return False
        if item.override_agent is not None or item.override_model is not None:
            return False
        if item.switch_session_id or item.resume_background_live_view:
            return False
        if item.system_reminders:
            return False
        command = item.command.strip()
        if command.startswith("/"):
            return False
        if EditableQueuedUserInputRecallBuilder._is_idle_notification(command):
            return False
        if TaskNotificationCodec.parse(command) is not None:
            return False
        return bool(command or item.images)

    @staticmethod
    def _is_idle_notification(text: str) -> bool:
        try:
            parsed = json.loads(text)
        except Exception:
            return False
        return isinstance(parsed, dict) and str(parsed.get("type") or "").strip() == "idle_notification"

    @staticmethod
    def _restore_images(items: list[UserInput]) -> list[PendingImageAttachment]:
        attachments: list[PendingImageAttachment] = []
        for item in items:
            for index, payload in enumerate(item.images, start=1):
                image_id = int(payload.get("id") or 0)
                filename = str(payload.get("filename") or f"pasted-image-{image_id or index}")
                attachment = PendingImageAttachment.from_payload(
                    cast(ImagePayload, payload),
                    fallback_filename=filename,
                )
                if attachment is not None:
                    attachments.append(attachment)
        return attachments

    @staticmethod
    def _restore_pasted_texts(items: list[UserInput]) -> list[PendingPastedTextAttachment]:
        attachments: list[PendingPastedTextAttachment] = []
        seen_ids: set[int] = set()
        for item in items:
            for payload in item.pasted_texts:
                text_id = int(payload.get("id") or 0)
                if text_id <= 0 or text_id in seen_ids:
                    continue
                content = str(payload.get("content") or "")
                if not content:
                    continue
                line_count = int(payload.get("line_count") or 0)
                attachments.append(
                    PendingPastedTextAttachment(
                        id=text_id,
                        content=content,
                        line_count=line_count,
                    )
                )
                seen_ids.add(text_id)
        return attachments


class TuiBackendAdapter:
    """TUI-owned backend adapter over session/runtime services."""

    def __init__(self, *, session_id: str | None = None) -> None:
        self._shell = Shell(session_id=session_id)
        self._shell.set_follow_up_dispatcher(self._dispatch_follow_up_user_input)
        self._shell.set_manual_compaction_handler(self._run_manual_compaction)
        self._runtime_init_task: asyncio.Task[None] | None = None
        self._queue_processor_task: asyncio.Task[None] | None = None
        self._queue_wakeup = asyncio.Event()
        self._submit_lock = asyncio.Lock()
        self._last_shell_result: str | None = None
        self._transcript_snapshot_cache: _TranscriptSnapshotCache | None = None

    @property
    def session_id(self) -> str | None:
        return self._shell.session_id

    def _queued_user_inputs(self) -> list[UserInput]:
        return [
            item
            for item in self._shell.queued_items()
            if isinstance(item, UserInput)
        ]

    def _wake_queue_processor(self) -> None:
        self._queue_wakeup.set()

    def command_palette_lines(self, *, limit: int = 18) -> list[str]:
        self._shell.refresh_slash_commands()
        names = sorted(self._shell.available_slash_commands)
        if not names:
            return ["No slash commands available."]
        lines = [f"/{name}" for name in names[:limit]]
        remaining = len(names) - len(lines)
        if remaining > 0:
            lines.append(f"... {remaining} more")
        return lines

    def command_palette_entries(self, *, mode: PromptMode, limit: int = 18) -> list[CommandPaletteEntry]:
        entries = sorted(
            self.slash_commands_for_mode(mode),
            key=lambda command: command.name,
        )
        return [
            CommandPaletteEntry(
                value=f"/{command.name}",
                description=command.description,
            )
            for command in entries[:limit]
        ]

    def command_palette_description(self, value: str) -> str:
        self._shell.refresh_slash_commands()
        command = self._shell.available_slash_commands.get(value.lstrip("/"))
        return command.description if command is not None else ""

    def slash_commands_for_mode(self, mode: PromptMode) -> list[SlashCommandLike]:
        self._shell.refresh_slash_commands()
        if mode == PromptMode.SHELL:
            return list(self._shell.available_shell_slash_commands.values())
        return list(self._shell.available_slash_commands.values())

    def queued_command_preview(self, *, limit: int = 4) -> list[QueuedCommandPreview]:
        return QueuedCommandPreviewFormatter.build(
            self._queued_user_inputs(),
            limit=limit,
        )

    def queued_command_count(self) -> int:
        return QueuedCommandPreviewFormatter.visible_count(self._queued_user_inputs())

    def pop_editable_queued_user_inputs(
        self,
        *,
        current_text: str,
        current_cursor_offset: int,
    ) -> EditableQueuedUserInputRecall | None:
        recall, remaining, removed_count = EditableQueuedUserInputRecallBuilder.pop_all(
            self._queued_user_inputs(),
            current_text=current_text,
            current_cursor_offset=current_cursor_offset,
        )
        if recall is None:
            return None
        self._shell.replace_queued_items(
            remaining,
            removed_count=removed_count,
        )
        return recall

    async def model_picker_entries(self) -> list[ModelPickerEntry]:
        if not await self._shell.await_runtime_initialization():
            return []
        model_card_manager.reload_from_shared_config()
        return [
            ModelPickerEntry(
                provider_id=model.provider_id or "",
                model_id=model.id,
                description=model.description or "",
            )
            for model in model_card_manager.get_all_models(kind="chat")
            if model.provider_id
        ]

    async def current_session_model(self) -> MessageModel:
        session_id, _ = await self._shell.ensure_session()
        return await self._shell.session_model_or_default(session_id)

    async def set_session_model(self, model: MessageModel) -> None:
        session_id, _ = await self._shell.ensure_session()
        set_current_model_label(f"{model.provider_id}/{model.model_id}")
        await Session.set_model(session_id, model)
        await self._shell.sync_session_runtime_preferences(session_id)

    async def set_permission_mode(self, permission_mode: PermissionModeLabel) -> None:
        session_id = self._shell.session_id
        if session_id:
            await Session.set_permission_mode(session_id, permission_mode)
            return
        SettingsStore.set_acp_permission_mode(
            permission_mode,
            project_root=self._shell.command_root(),
        )

    async def run_btw(self, question: str, *, abort: asyncio.Event) -> BtwResult:
        if not await self._shell.await_runtime_initialization():
            return BtwResult(error="Runtime not ready.")
        session_id = self._shell.session_id
        if not session_id:
            return BtwResult(error="No active session")
        history = await Session.stream_messages(session_id)
        return await ask_btw(question, session_id, history, abort=abort)

    async def run_compact(self, arguments: str) -> str | None:
        return await self._run_manual_compaction(arguments)

    async def sync_runtime_preferences(self) -> None:
        await self._shell.sync_session_runtime_preferences(self._shell.session_id)

    async def start(self) -> None:
        await storage_db.init()
        await instance_bootstrap_foreground()
        self._runtime_init_task = asyncio.create_task(instance_bootstrap_background())
        self._shell.attach_runtime_initialization(self._runtime_init_task)
        await self._shell.await_runtime_initialization()
        if self._shell.session_id is not None:
            await self._shell.switch_foreground_session(self._shell.session_id, repaint=False)
        else:
            await self._shell.sync_session_context_tokens(self._shell.session_id)
            await self._shell.sync_session_runtime_preferences()
        # The fullscreen TUI owns the terminal surface. Reusing Shell's
        # notification watcher here would re-launch the previous terminal render watcher when
        # the session flips to busy, causing duplicate stdout rendering inside
        # the alt-screen REPL.
        await skill_scanner.scan()
        self._shell.refresh_slash_commands()
        self._queue_processor_task = asyncio.create_task(self._queue_processor())

    async def stop(self) -> None:
        if self._queue_processor_task is not None:
            self._queue_processor_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._queue_processor_task
            self._queue_processor_task = None
        await self._shell.stop_command_worker()
        if self._runtime_init_task is not None:
            if self._runtime_init_task.done():
                with suppress(asyncio.CancelledError, Exception):
                    await self._runtime_init_task
            else:
                self._runtime_init_task.cancel()
                with suppress(asyncio.CancelledError):
                    await self._runtime_init_task

    def cancel_active_turn(self) -> bool:
        session_id = self._shell.session_id
        if not session_id or not SessionPrompt.is_active(session_id):
            return False
        SessionPrompt.cancel(session_id)
        return True

    async def should_queue_user_input(self) -> bool:
        if not await self._shell.await_runtime_initialization():
            return False
        if self._submit_lock.locked():
            return True
        if self._queued_user_inputs():
            return True
        session_id = self._shell.session_id
        if not session_id:
            return False
        if SessionPrompt.is_active(session_id):
            return True
        with suppress(LookupError):
            return SessionStatus.get(session_id).type == "busy"
        return False

    async def enqueue_user_input(self, payload: UserInput) -> bool:
        if not await self._shell.await_runtime_initialization():
            return False
        self._shell.enqueue_command(payload)
        self._wake_queue_processor()
        return True

    async def submit_user_input(self, payload: UserInput) -> bool:
        if not await self._shell.await_runtime_initialization():
            return False
        try:
            async with self._submit_lock:
                return await self._submit_user_input_now(payload)
        finally:
            self._wake_queue_processor()

    async def _queue_processor(self) -> None:
        while True:
            if not self._queued_user_inputs():
                self._queue_wakeup.clear()
                await self._queue_wakeup.wait()
                continue
            if await self._queue_processing_blocked():
                await asyncio.sleep(0.05)
                continue
            try:
                queued_payload = self._shell.queue_get_nowait()
            except asyncio.QueueEmpty:
                await asyncio.sleep(0)
                continue
            batch_count = 1
            try:
                if not isinstance(queued_payload, UserInput):
                    continue
                if self._is_batchable_prompt_payload(queued_payload):
                    queued_payload, batch_count = self._drain_batchable_prompt_payloads(
                        queued_payload
                    )
                async with self._submit_lock:
                    await self._submit_user_input_now(queued_payload)
            except Exception:
                logger.exception("[TUI] queue processor failed")
            finally:
                self._shell.queue_task_done(batch_count)
                self._wake_queue_processor()

    async def _queue_processing_blocked(self) -> bool:
        if self._submit_lock.locked():
            return True
        session_id = self._shell.session_id
        if not session_id:
            return False
        if SessionPrompt.is_active(session_id):
            return True
        with suppress(LookupError):
            return SessionStatus.get(session_id).type == "busy"
        return False

    def _drain_batchable_prompt_payloads(
            self,
            head: UserInput,
    ) -> tuple[UserInput, int]:
        batched: list[UserInput] = [head]
        while True:
            try:
                next_item = self._shell.queue_peek()
            except asyncio.QueueEmpty:
                break
            if not isinstance(next_item, UserInput):
                break
            if not self._can_batch_prompt_payloads(head, next_item):
                break
            batched.append(self._shell.queue_get_nowait())
        if len(batched) == 1:
            return head, 1
        return self._join_batched_prompt_payloads(batched), len(batched)

    def _is_batchable_prompt_payload(self, payload: UserInput) -> bool:
        command = payload.command.strip()
        if payload.mode != PromptMode.AGENT or not command:
            return False
        if payload.images or payload.system_reminders:
            return False
        if payload.switch_session_id or payload.resume_background_live_view:
            return False
        if payload.override_agent is not None or payload.override_model is not None:
            return False
        return parse_slash_command_call(
            command,
            known_command_names=self._shell.available_slash_commands.keys(),
        ) is None

    def _can_batch_prompt_payloads(self, head: UserInput, nxt: UserInput) -> bool:
        return (
            self._is_batchable_prompt_payload(head)
            and self._is_batchable_prompt_payload(nxt)
            and nxt.status == head.status
        )

    @staticmethod
    def _join_batched_prompt_payloads(payloads: list[UserInput]) -> UserInput:
        head = payloads[0]
        return UserInput(
            mode=head.mode,
            command="\n".join(
                payload.command.strip()
                for payload in payloads
                if payload.command.strip()
            ),
            status=head.status,
        )

    async def _submit_user_input_now(self, payload: UserInput) -> bool:
        text = self._expanded_command(payload)
        self._shell.refresh_slash_commands()
        if payload.resume_background_live_view:
            session_id = self._shell.session_id
            if not session_id:
                return False
            await self._shell.switch_foreground_session(session_id, repaint=False)
            return True
        if payload.switch_session_id:
            await self._shell.switch_foreground_session(payload.switch_session_id, repaint=False)
            return True
        if payload.mode == PromptMode.SHELL:
            await self._run_shell_command_without_console(text)
            return True
        if cmd_call := parse_slash_command_call(
                text,
                known_command_names=self._shell.available_slash_commands.keys(),
        ):
            await self._run_agent_slash_command(cmd_call[0], cmd_call[1], payload)
            return True
        if payload.mode == PromptMode.AGENT and payload.status == PromptStatus.PLAN:
            await self._submit_plan_user_input(payload)
            return True
        session_id, _ = await self._shell.ensure_session()
        await self._shell.sync_session_runtime_preferences(session_id)
        if payload.status != PromptStatus.PLAN:
            await Session.set_runtime_permission(
                session_id,
                prompt_status_runtime_permissions(payload.status),
            )
        model = await self._shell.session_model_or_default(session_id)
        if payload.override_model is not None:
            model = payload.override_model
            set_current_model_label(f"{model.provider_id}/{model.model_id}")
        resolved_parts = await self._shell.resolve_user_parts(payload)
        prompt_input = await self._shell.build_prompt_input(
            session_id=session_id,
            model=model,
            parts=resolved_parts,
            override_agent=payload.override_agent,
            use_session_agent=payload.override_agent is None,
        )
        await SessionPrompt.prompt(prompt_input)
        while await self._shell.session_has_pending_followup(session_id):
            await SessionPrompt.loop(LoopInput(session_id=session_id))
        return True

    async def _submit_plan_user_input(self, payload: UserInput) -> None:
        text = self._expanded_command(payload).strip()
        if not text and not payload.images and not payload.pasted_texts:
            return
        session_id, _ = await self._shell.ensure_session()
        await self._shell.sync_session_runtime_preferences(session_id)
        model = await self._shell.session_model_or_default(session_id)
        resolved_parts = await self._shell.resolve_user_parts(payload)
        prompt_input = await self._shell.build_prompt_input(
            session_id=session_id,
            model=model,
            parts=resolved_parts,
            override_agent="plan",
            use_session_agent=False,
        )
        await SessionPrompt.prompt(prompt_input)
        while await self._shell.session_has_pending_followup(session_id):
            await SessionPrompt.loop(LoopInput(session_id=session_id))

    @staticmethod
    def _expanded_command(payload: UserInput) -> str:
        if not payload.pasted_texts:
            return payload.command
        contents_by_id = {
            int(item.get("id") or 0): str(item.get("content") or "")
            for item in payload.pasted_texts
            if int(item.get("id") or 0) > 0
        }
        return PastedTextReferenceCodec.expand(payload.command, contents_by_id)

    async def _dispatch_follow_up_user_input(self, payload: UserInput) -> None:
        if self._submit_lock.locked():
            await self._submit_user_input_now(payload)
            return
        await self.submit_user_input(payload)

    async def _run_manual_compaction(self, custom_prompt: str) -> str | None:
        session_id = self._shell.session_id
        if not session_id:
            return "No active session to summarize."
        if not await self._shell.await_runtime_initialization():
            return "Runtime not ready."
        decision = await ManualCompactionGate.decision(session_id)
        if decision is not None:
            return decision.message
        messages = await Session.stream_messages(session_id)
        if not any(isinstance(message.info, UserMessage) for message in messages):
            return "No conversation history to summarize in the current session."
        try:
            model = await self._shell.session_model_or_default(session_id)
            prompt_input = await self._shell.build_prompt_input(
                session_id=session_id,
                model=model,
                parts=[CompactionPart(
                    id="",
                    message_id="",
                    session_id="",
                    auto=False,
                    prompt=custom_prompt or None,
                )],
            )
            await SessionPrompt.prompt(prompt_input)
            while await self._shell.session_has_pending_followup(session_id):
                await SessionPrompt.loop(LoopInput(session_id=session_id))
        except Exception as exc:
            return f"Failed to summarize session: {exc}"
        return None

    async def _run_agent_slash_command(
            self,
            name: str,
            arguments: str,
            payload: UserInput,
    ) -> None:
        command_spec = self._shell.agent_command_map.get(name)
        if command_spec is not None and command_spec.kind == "markdown":
            rendered = await CommandTemplateRenderer.render(
                command_spec,
                arguments,
                cwd=self._shell.command_root(),
            )
            await self._dispatch_follow_up_user_input(
                UserInput(
                    mode=PromptMode.AGENT,
                    command=rendered,
                    status=payload.status,
                    override_agent=command_spec.agent,
                    override_model=ModelReferenceParser.parse(command_spec.model),
                )
            )
            return

        if command_spec is None and name in self._shell.available_skill_commands:
            await self._run_skill_command_without_liveview(name, arguments, payload)
            return

        command = shell_slash_registry.find_command(name)
        if command is not None:
            result = command.func(self._shell, arguments)
            if isinstance(result, asyncio.Future):
                await result
            elif hasattr(result, "__await__"):
                await result
            return

        await self._shell.run_slash_command(name, arguments)

    async def _run_skill_command_without_liveview(
            self,
            name: str,
            arguments: str,
            payload: UserInput,
    ) -> None:
        skill_card = await skill_scanner.resolve_skill(name)
        if skill_card is None:
            await self._shell.run_skill_command(name, arguments)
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
            cwd=self._shell.command_root(),
        )
        await self._dispatch_follow_up_user_input(
            UserInput(
                mode=PromptMode.AGENT,
                command=rendered,
                status=payload.status,
            )
        )

    def consume_last_shell_result(self) -> str | None:
        result = self._last_shell_result
        self._last_shell_result = None
        return result

    async def snapshot(self, *, width: int = 120, viewed_session_id: str | None = None) -> BackendSnapshot:
        session_id = self._shell.session_id
        requested_viewed_session_id = (viewed_session_id or "").strip() or None
        resolved_viewed_session_id = requested_viewed_session_id or self._viewed_transcript_session_id(session_id)
        transcript_session_id = resolved_viewed_session_id or session_id
        status = SessionStatus.get(session_id).type if session_id else "idle"
        transcript, transcript_blocks = await self._render_transcript_snapshot(
            transcript_session_id=transcript_session_id,
            width=width,
            tail_collapsed_group_active=status == "busy",
        )
        model_label = await self._current_model_label(session_id)
        permission_mode: PermissionModeLabel = "ask"
        if session_id:
            config = await Session.get_config(session_id)
            permission_mode = config.permission_mode
        last_user_agent = await Session.get_last_user_agent(session_id) if session_id else None
        tokens = await load_session_visible_token_total(transcript_session_id) if transcript_session_id else 0
        pending_permissions = self._pending_permissions(session_id)
        pending_questions = self._pending_questions(session_id)
        pending_teammate_notices = self._pending_teammate_notices(session_id)
        teammate_parent_session_available = self._teammate_parent_session_available(session_id)
        pending_permission_count = len(pending_permissions)
        pending_question_count = len(pending_questions)
        viewed_team_mode = await self._current_viewed_teammate_mode(
            session_id=session_id,
            viewed_session_id=resolved_viewed_session_id,
        )
        tasks = self._render_task_snapshot(
            pending_permissions=pending_permissions,
            pending_questions=pending_questions,
        )
        session_tasks = await _SessionTaskPreviewBuilder.build(session_id)
        session_title = await self._current_session_title(session_id)
        typed_items = self._queued_user_inputs()
        return BackendSnapshot(
            session_id=session_id,
            session_title=session_title,
            model_label=model_label,
            log_path=current_log_file().as_posix(),
            busy=status == "busy",
            status_label=status,
            permission_mode=permission_mode,
            transcript=transcript,
            transcript_blocks=transcript_blocks,
            context_tokens=tokens,
            tasks=tasks.body,
            task_count=tasks.count,
            queued_command_count=QueuedCommandPreviewFormatter.visible_count(typed_items),
            pending_permission_count=pending_permission_count,
            pending_question_count=pending_question_count,
            pending_permission=pending_permissions[0] if pending_permissions else None,
            pending_question=pending_questions[0] if pending_questions else None,
            pending_permissions=pending_permissions,
            pending_questions=pending_questions,
            task_snapshot=tasks.snapshot,
            session_tasks=session_tasks,
            pending_teammate_notices=pending_teammate_notices,
            teammate_parent_session_available=teammate_parent_session_available,
            viewed_transcript_session_id=resolved_viewed_session_id,
            viewed_team_mode=viewed_team_mode,
            last_user_agent=last_user_agent,
        )

    @staticmethod
    def _normalize_rules(rules) -> tuple[tuple[str, str, str], ...]:
        if not rules:
            return ()
        normalized: list[tuple[str, str, str]] = []
        for rule in rules:
            normalized.append((rule.permission, rule.pattern, rule.action))
        return tuple(sorted(normalized))

    async def _current_viewed_teammate_mode(
            self,
            *,
            session_id: str | None,
            viewed_session_id: str | None,
    ) -> str:
        current_session_id = (session_id or "").strip()
        target_session_id = (viewed_session_id or "").strip()
        if not target_session_id or target_session_id == current_session_id:
            return ""
        if teammate_manager.get_teammate(target_session_id) is None:
            return ""
        row = await Session.get(target_session_id)
        if row is None:
            return ""
        from we0_agent.core.team.mailbox import TeamMailbox

        rules = Session.display_permission_rules(
            session_id=target_session_id,
            directory=row.directory,
        ) or []
        normalized = self._normalize_rules(rules)
        if normalized == self._normalize_rules(TeamMailbox.build_permission_rules_for_mode("plan")):
            return "plan"
        if normalized == self._normalize_rules(TeamMailbox.build_permission_rules_for_mode("bypassPermissions")):
            return "bypassPermissions"
        if normalized == self._normalize_rules(TeamMailbox.build_permission_rules_for_mode("acceptEdits")):
            return "acceptEdits"
        return "default"

    async def _render_transcript_snapshot(
            self,
            *,
            transcript_session_id: str | None,
            width: int,
            tail_collapsed_group_active: bool,
    ) -> tuple[str, list[TranscriptBlock]]:
        if not transcript_session_id:
            self._transcript_snapshot_cache = None
            return "", []
        history_stats = await Session.history_stats(transcript_session_id)
        revert = await self._current_revert(transcript_session_id)
        base_cache_key = (
            transcript_session_id,
            tail_collapsed_group_active,
            history_stats,
            revert.model_dump_json() if revert is not None else "",
        )
        cached = self._transcript_snapshot_cache
        if cached is not None and cached.key == base_cache_key:
            return cached.transcript, cached.transcript_blocks

        messages = await Session.stream_messages(transcript_session_id)
        transcript_blocks = await self._render_transcript_blocks(
            messages,
            revert=revert,
            session_id=transcript_session_id,
            width=width,
            tail_collapsed_group_active=tail_collapsed_group_active,
        )
        transcript = build_transcript_text(
            messages,
            revert=revert,
            session_id=transcript_session_id,
            width=width,
            tail_collapsed_group_active=tail_collapsed_group_active,
        )
        self._transcript_snapshot_cache = _TranscriptSnapshotCache(
            key=base_cache_key,
            transcript=transcript,
            transcript_blocks=transcript_blocks,
        )
        return transcript, transcript_blocks

    @staticmethod
    def _pending_teammate_notices(
            session_id: str | None,
    ) -> tuple[PendingTeammateNotice, ...]:
        if not session_id:
            return ()
        scope_session_id = session_id
        teammate = teammate_manager.get_teammate(session_id)
        if teammate is not None:
            lead_session_id = (teammate.lead_session_id or "").strip()
            if lead_session_id:
                scope_session_id = lead_session_id
        return tuple(
            PendingTeammateNotice(
                sender=payload.sender,
                session_id=(
                    recipient.session_id
                    if (recipient := teammate_manager.get_by_name(payload.team_name, payload.sender)) is not None
                    else ""
                ),
                team_name=payload.team_name,
                count=max(int(payload.count or 0), 1),
            )
            for payload in team_message_dispatcher.pending_payloads(scope_session_id)
            if getattr(payload, "sender", "").strip()
            and not teammate_manager.is_hidden_identity(payload.team_name, payload.sender)
        )

    @staticmethod
    def _teammate_parent_session_available(session_id: str | None) -> bool:
        if not session_id:
            return False
        teammate = teammate_manager.get_teammate(session_id)
        if teammate is None:
            return False
        lead_session_id = (teammate.lead_session_id or "").strip()
        return bool(lead_session_id and lead_session_id != session_id)

    async def _run_shell_command_without_console(self, command: str) -> None:
        if not command.strip():
            return

        self._shell.refresh_slash_commands()
        if cmd_call := parse_slash_command_call(
                command,
                known_command_names=self._shell.available_shell_slash_commands.keys(),
        ):
            if self._shell.shell_command_map.get(cmd_call[0]) is not None:
                result = await self._shell.run_slash_command(cmd_call[0], cmd_call[1])
                if result:
                    await self._record_shell_turn(
                        command=command,
                        stdout=result,
                        stderr="",
                        exit_code=0,
                        force_inject_context=False,
                    )
                return
            await self._record_shell_turn(
                command=command,
                stdout="",
                stderr=f'"/{cmd_call[0]}" is not available in shell mode.',
                exit_code=127,
                force_inject_context=False,
            )
            return

        stripped_cmd = command.strip()
        try:
            split_cmd = stripped_cmd.split()
        except Exception:
            split_cmd = []
        if split_cmd and len(split_cmd) == 2 and split_cmd[0] == "cd":
            await self._record_shell_turn(
                command=command,
                stdout="",
                stderr="Warning: directory changes are not preserved across command executions.",
                exit_code=0,
                force_inject_context=False,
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
            await self._record_shell_turn(
                command=command,
                stdout=stdout_text,
                stderr=stderr_text,
                exit_code=proc.returncode or 0,
                force_inject_context=bool(stdout_text.strip()),
            )
        except Exception as exc:
            self._shell.pending_shell_context = None
            await self._record_shell_turn(
                command=command,
                stdout="",
                stderr=f"Failed to run shell command: {exc}",
                exit_code=1,
                force_inject_context=False,
            )

    async def _record_shell_turn(
            self,
            *,
            command: str,
            stdout: str,
            stderr: str,
            exit_code: int,
            force_inject_context: bool,
    ) -> None:
        session_id, _ = await self._shell.ensure_session()
        model = await self._shell.session_model_or_default(session_id)
        input_prompt = await self._shell.build_prompt_input(
            session_id=session_id,
            model=model,
            parts=[
                TextPart(
                    id="",
                    message_id="",
                    session_id="",
                    text=f"<bash-input>{escape(command)}</bash-input>",
                    time=TimeStart(start=0),
                )
            ],
        )
        await create_user_message(input_prompt)
        output_text = (
            f"<bash-stdout>{escape(stdout)}</bash-stdout>"
            f"<bash-stderr>{escape(stderr)}</bash-stderr>"
        )
        output_prompt = await self._shell.build_prompt_input(
            session_id=session_id,
            model=model,
            parts=[
                TextPart(
                    id="",
                    message_id="",
                    session_id="",
                    text=output_text,
                    time=TimeStart(start=0),
                )
            ],
        )
        await create_user_message(output_prompt)
        self._shell.pending_shell_context = PendingShellContext(
            command=command,
            stdout=stdout,
            stderr=stderr,
            exit_code=exit_code,
            inject=force_inject_context and bool(stdout.strip()),
        )

    async def reply_permission(self, request_id: str, reply: Reply, message: str | None = None) -> None:
        await PermissionNext.reply(request_id=request_id, reply=reply, message=message)

    async def reply_question(self, request_id: str, answers: list[list[str]]) -> None:
        await Question.reply(request_id=request_id, answers=answers)

    async def reject_question(self, request_id: str) -> None:
        await Question.reject(request_id=request_id)

    async def _current_model_label(self, session_id: str | None) -> str:
        if session_id:
            with suppress(Exception):
                config = await Session.get_config(session_id)
                return f"{config.model.provider_id}/{config.model.model_id}"
        return ""

    async def _current_session_title(self, session_id: str | None) -> str:
        if not session_id:
            return ""
        with suppress(Exception):
            row = await Session.get(session_id)
            if row is not None:
                return (row.title or "").strip()
        return ""

    async def _render_transcript_blocks(
            self,
            messages: list,
            *,
            revert: SessionRevert | None,
            session_id: str | None,
            width: int,
            tail_collapsed_group_active: bool = False,
    ) -> list[TranscriptBlock]:
        return build_transcript_blocks(
            messages,
            revert=revert,
            session_id=session_id,
            width=width,
            tail_collapsed_group_active=tail_collapsed_group_active,
        )

    async def _current_revert(self, session_id: str | None) -> SessionRevert | None:
        if not session_id:
            return None
        row = await Session.get(session_id)
        if row is None:
            return None
        return Session.from_row(row).revert

    @staticmethod
    def _viewed_transcript_session_id(session_id: str | None) -> str | None:
        normalized_session_id = (session_id or "").strip()
        if not normalized_session_id:
            return None
        teammate = teammate_manager.get_teammate(normalized_session_id)
        if teammate is None:
            return None
        claimed = teammate_manager.peek_claimed_message(normalized_session_id)
        if claimed is None:
            return None
        sender = (claimed.from_agent or "").strip()
        if not sender or sender == "team-lead":
            return None
        sender_info = teammate_manager.get_by_name(teammate.team_name, sender)
        if sender_info is None:
            return None
        sender_session_id = (sender_info.session_id or "").strip()
        if not sender_session_id or sender_session_id == normalized_session_id:
            return None
        return sender_session_id

    def _render_task_snapshot(
            self,
            *,
            pending_permissions: list[PermissionRequest] | None = None,
            pending_questions: list[QuestionAskedPayload] | None = None,
    ) -> "_TaskSnapshotText":
        snapshot = build_task_snapshot()
        snapshot = _TaskSnapshotInterruptAdapter.apply(
            snapshot,
            pending_permissions=pending_permissions or [],
            pending_questions=pending_questions or [],
        )
        snapshot = _TaskSnapshotInterruptAdapter.active_only(snapshot)
        if not snapshot.items:
            return _TaskSnapshotText(body="", count=0, snapshot=snapshot)
        return _TaskSnapshotText(
            body=TaskSidebarFormatter.render(snapshot, limit=TaskSidebarFormatter.default_limit()),
            count=len(snapshot.items),
            snapshot=snapshot,
        )

    def _format_shell_result(
            self,
            *,
            command: str,
            stdout: str,
            stderr: str,
            exit_code: int,
    ) -> str:
        lines = [f"$ {command}", f"exit_code: {exit_code}"]
        if stdout.strip():
            stdout_lines = stdout.strip().splitlines()
            lines.append("stdout:")
            lines.extend(stdout_lines[:8])
            if len(stdout_lines) > 8:
                lines.append(f"... {len(stdout_lines) - 8} more stdout lines")
        if stderr.strip():
            stderr_lines = stderr.strip().splitlines()
            lines.append("stderr:")
            lines.extend(stderr_lines[:8])
            if len(stderr_lines) > 8:
                lines.append(f"... {len(stderr_lines) - 8} more stderr lines")
        return "\n".join(lines)

    def _first_pending_permission(self, session_id: str | None) -> PermissionRequest | None:
        pending = self._pending_permissions(session_id)
        return pending[0] if pending else None

    def _first_pending_question(self, session_id: str | None) -> QuestionAskedPayload | None:
        pending = self._pending_questions(session_id)
        return pending[0] if pending else None

    def _pending_permission_count(self, session_id: str | None) -> int:
        return len(self._pending_permissions(session_id))

    def _pending_question_count(self, session_id: str | None) -> int:
        return len(self._pending_questions(session_id))

    def _pending_permissions(self, session_id: str | None) -> list[PermissionRequest]:
        overlay_session_id = self._overlay_target_session_id(session_id)
        if not overlay_session_id:
            return []
        state = get_permission_state()
        pending: list[PermissionRequest] = []
        for item in state["pending"].values():
            info = item["info"]
            # Fullscreen TUI keeps a single interactive REPL owner. Worker /
            # teammate requests must be promoted to their resolved scope
            # session instead of behaving like separate active windows.
            target_session_id = PermissionScopeResolver.scope_session_id_from_metadata(
                info.metadata,
                info.session_id,
            )
            if target_session_id == overlay_session_id:
                pending.append(info)
        return pending

    def _pending_questions(self, session_id: str | None) -> list[QuestionAskedPayload]:
        overlay_session_id = self._overlay_target_session_id(session_id)
        if not overlay_session_id:
            return []
        pending: list[QuestionAskedPayload] = []
        for item in Question.list_pending():
            target_session_id = PermissionScopeResolver.scope_session_id_from_metadata(
                item.metadata,
                item.session_id,
            )
            if target_session_id == overlay_session_id:
                pending.append(item)
        return pending

    @staticmethod
    def _overlay_target_session_id(session_id: str | None) -> str | None:
        normalized = (session_id or "").strip()
        if not normalized:
            return None
        foreground_session_id = foreground_session_store.current()
        if foreground_session_id and foreground_session_id != normalized:
            return normalized
        return PermissionScopeResolver.sync_scope_session_id(normalized)


@dataclass(slots=True)
class _TaskSnapshotText:
    body: str
    count: int
    snapshot: TaskSnapshot | None = None

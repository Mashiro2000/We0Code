from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import acp
from acp.schema import Cost, PlanEntry, SessionInfoUpdate, UsageUpdate
from loguru import logger

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.bus_message import (
    MessagePartDeltaPayload,
    MessagePartUpdatedPayload,
    MessageUpdatedPayload,
    SessionErrorPayload,
    SessionInfoPayload,
)
from we0_agent.common.domain.entities.permission import PermissionAskedPayload
from we0_agent.core.bus.bus import Bus, BusEvents
from we0_agent.core.permission.permission import PermissionNext
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.message import (
    AssistantMessage,
    ReasoningPart,
    TextPart,
    ToolPart,
    ToolStateCompleted,
    ToolStateError,
)
from we0_agent.core.session.message_access import ToolStateReader
from .config_options import ACPConfigState, PermissionMode
from .helpers import (
    iso_from_millis,
    render_message_error,
    tool_call_snapshot,
)
from .models import ACPBridgeState
from .permissions import (
    apply_permission_response,
    build_plan_exit_permission_options,
    build_permission_options,
    build_permission_tool_call,
)
from .plan_updates import (
    build_plan_update,
    build_todo_plan_entries_from_tool_input,
    plan_entries_key,
)
from .types import ClientSessionUpdate
from .usage import token_total


class ACPStreamBridge:
    def __init__(
            self,
            *,
            client: acp.Client,
            session_id: str,
            base_cost: float = 0.0,
            config: ACPConfigState | None = None,
            plan_loader: Callable[[], Awaitable[list[PlanEntry]]] | None = None,
            on_mode_change: Callable[[str], Awaitable[None]] | None = None,
            on_permission_mode_change: Callable[[PermissionMode], Awaitable[None]] | None = None,
    ) -> None:
        self._client = client
        self._session_id = session_id
        self._base_cost = max(float(base_cost or 0.0), 0.0)
        self._config = config or ACPConfigState()
        self._plan_loader = plan_loader
        self._on_mode_change = on_mode_change
        self._on_permission_mode_change = on_permission_mode_change
        self._state = ACPBridgeState()

    @property
    def visible_output_emitted(self) -> bool:
        return self._state.visible_output_emitted

    def subscribe(self) -> None:
        self._state.unsubs.extend([
            Bus.subscribe(BusEvents.SessionUpdated, self._on_session_updated),
            Bus.subscribe(BusEvents.MessageUpdated, self._on_message_updated),
            Bus.subscribe(BusEvents.MessagePartUpdated, self._on_part_updated),
            Bus.subscribe(BusEvents.MessagePartDelta, self._on_part_delta),
            Bus.subscribe(BusEvents.PermissionAsked, self._on_permission_asked),
            Bus.subscribe(BusEvents.SessionError, self._on_session_error),
        ])

    async def aclose(self) -> None:
        for unsub in self._state.unsubs:
            unsub()
        self._state.unsubs.clear()

    async def _emit_update(self, update: ClientSessionUpdate) -> None:
        await self._client.session_update(
            session_id=self._session_id,
            update=update,
        )

    async def _on_session_updated(self, msg: Any) -> None:
        payload: SessionInfoPayload = msg.payload
        if payload.info.id != self._session_id:
            return
        update: ClientSessionUpdate = SessionInfoUpdate(
            session_update="session_info_update",
            title=payload.info.title,
            updated_at=iso_from_millis(payload.info.time.updated),
        )
        await self._emit_update(update)

    async def _on_message_updated(self, msg: Any) -> None:
        payload: MessageUpdatedPayload = msg.payload
        info = payload.info
        if getattr(info, "session_id", None) != self._session_id:
            return
        if not isinstance(info, AssistantMessage):
            return
        self._state.assistant_message_ids.add(info.id)
        if self._config.usage_updates == "on":
            usage_update = await self._build_usage_update(info)
            if usage_update is not None:
                await self._emit_update(usage_update)
        rendered_error = render_message_error(info.error)
        if rendered_error and not self._state.visible_output_emitted:
            self._state.visible_output_emitted = True
            await self._emit_update(acp.update_agent_message_text(rendered_error))

    async def _build_usage_update(self, info: AssistantMessage) -> UsageUpdate | None:
        used = token_total(info.tokens)
        total_cost = max(self._base_cost + float(info.cost or 0.0), 0.0)
        if used <= 0 and total_cost <= 0:
            return None

        size = self._usage_context_window(info)

        if size <= 0:
            size = used

        cost = Cost(amount=total_cost, currency="USD") if total_cost > 0 else None
        usage_key = (max(used, 0), max(size, 0), round(total_cost, 8))
        if self._state.last_usage_key == usage_key:
            return None
        self._state.last_usage_key = usage_key
        return UsageUpdate(
            session_update="usage_update",
            used=usage_key[0],
            size=usage_key[1],
            cost=cost,
        )

    @staticmethod
    def _usage_context_window(info: AssistantMessage) -> int:
        try:
            model_card = model_card_manager.find_model(info.model_id, info.provider_id, kind="chat")
        except KeyError:
            return 0
        return max(int(model_card.get_context_window() or 0), 0)

    async def _on_part_delta(self, msg: Any) -> None:
        payload: MessagePartDeltaPayload = msg.payload
        if payload.session_id != self._session_id:
            return
        if payload.message_id not in self._state.assistant_message_ids:
            return
        if payload.field == "text" and payload.delta:
            self._state.streamed_text_parts.add(payload.part_id)
            self._state.visible_output_emitted = True
            await self._emit_update(acp.update_agent_message_text(payload.delta))
            return
        if payload.field == "reasoning" and payload.delta:
            if self._config.reasoning_visibility != "show":
                return
            self._state.streamed_reasoning_parts.add(payload.part_id)
            self._state.visible_output_emitted = True
            await self._emit_update(acp.update_agent_thought_text(payload.delta))

    async def _on_part_updated(self, msg: Any) -> None:
        payload: MessagePartUpdatedPayload = msg.payload
        part = payload.part
        if part.session_id != self._session_id:
            return

        if isinstance(part, TextPart):
            if part.message_id not in self._state.assistant_message_ids:
                return
            if part.id in self._state.streamed_text_parts or not part.text:
                return
            self._state.streamed_text_parts.add(part.id)
            self._state.visible_output_emitted = True
            await self._emit_update(acp.update_agent_message_text(part.text))
            return

        if isinstance(part, ReasoningPart):
            if part.message_id not in self._state.assistant_message_ids:
                return
            if part.id in self._state.streamed_reasoning_parts or not part.text:
                return
            if self._config.reasoning_visibility != "show":
                return
            self._state.streamed_reasoning_parts.add(part.id)
            self._state.visible_output_emitted = True
            await self._emit_update(acp.update_agent_thought_text(part.text))
            return

        if not isinstance(part, ToolPart):
            return
        if part.message_id not in self._state.assistant_message_ids:
            return
        await self._emit_tool_update(part)

    async def _emit_tool_update(self, part: ToolPart) -> None:
        if part.tool == Constants.ToolNames.TODO_WRITE:
            await self._emit_todo_plan_update(part)
            return

        snapshot = tool_call_snapshot(part)
        if snapshot is None:
            return

        status = snapshot["status"]
        if status in {"completed", "failed"}:
            self._state.visible_output_emitted = True

        last_status = self._state.tool_states.get(part.call_id)

        if part.call_id not in self._state.tool_states:
            self._state.tool_states[part.call_id] = status
            start_update = acp.start_tool_call(
                tool_call_id=part.call_id,
                title=snapshot["title"],
                kind=snapshot["kind"],
                status=status,
                locations=snapshot["locations"],
                raw_input=snapshot["raw_input"],
                raw_output=snapshot["raw_output"],
                content=snapshot["content"],
            )
            if snapshot["field_meta"]:
                start_update = start_update.model_copy(update={"field_meta": snapshot["field_meta"]})
            await self._emit_update(start_update)
            await self._maybe_emit_plan_update(part.tool, status)
            await self._maybe_emit_mode_transition(part.tool, status)
            return

        if last_status == status and snapshot["content"] is None and snapshot["raw_output"] is None:
            return

        self._state.tool_states[part.call_id] = status
        progress_update = acp.update_tool_call(
            tool_call_id=part.call_id,
            title=snapshot["title"],
            kind=snapshot["kind"],
            status=status,
            locations=snapshot["locations"],
            raw_input=snapshot["raw_input"],
            raw_output=snapshot["raw_output"],
            content=snapshot["content"],
        )
        if snapshot["field_meta"]:
            progress_update = progress_update.model_copy(update={"field_meta": snapshot["field_meta"]})
        await self._emit_update(progress_update)
        await self._maybe_emit_plan_update(part.tool, status)
        await self._maybe_emit_mode_transition(part.tool, status)

    async def _emit_todo_plan_update(self, part: ToolPart) -> None:
        input_entries = build_todo_plan_entries_from_tool_input(ToolStateReader.input_dict(part.state))
        if input_entries is not None:
            await self._emit_plan_entries(input_entries)

        if isinstance(part.state, ToolStateCompleted):
            await self._maybe_emit_plan_update(part.tool, "completed")
            return

        if isinstance(part.state, ToolStateError):
            await self._maybe_emit_plan_update(part.tool, "failed")

    async def _emit_plan_entries(self, entries: list[PlanEntry]) -> None:
        key = plan_entries_key(entries)
        if self._state.last_plan_key == key:
            return
        self._state.last_plan_key = key
        await self._emit_update(build_plan_update(entries))

    async def _maybe_emit_plan_update(self, tool_name: str, status: str) -> None:
        if self._plan_loader is None or status not in {"completed", "failed"}:
            return
        if tool_name not in {
            Constants.ToolNames.TASK_CREATE,
            Constants.ToolNames.TASK_UPDATE,
            Constants.ToolNames.TASK_LIST,
            Constants.ToolNames.TODO_WRITE,
        }:
            return
        try:
            entries = await self._plan_loader()
        except Exception as exc:
            logger.warning("ACP plan update skipped for session {}: {}", self._session_id, exc)
            return
        await self._emit_plan_entries(entries)

    async def _maybe_emit_mode_transition(self, tool_name: str, status: str) -> None:
        if status != "completed" or self._on_mode_change is None:
            return
        if tool_name == Constants.ToolNames.ENTER_PLAN_MODE:
            await self._on_mode_change("plan")
            return
        if tool_name == Constants.ToolNames.EXIT_PLAN_MODE:
            await self._on_mode_change("build")

    async def _on_permission_asked(self, msg: Any) -> None:
        payload: PermissionAskedPayload = msg.payload
        if payload.session_id != self._session_id:
            return

        if payload.permission == Constants.PermissionNames.PLAN_EXIT:
            await self._handle_plan_exit_permission(payload)
            return

        if self._config.permission_mode == "reject":
            await PermissionNext.reply(payload.id, "reject")
            return
        if self._config.permission_mode == "allow_once":
            await PermissionNext.reply(payload.id, "once")
            return
        if self._config.permission_mode == "bypass":
            await PermissionNext.reply(payload.id, "always")
            return

        try:
            response = await self._client.request_permission(
                session_id=self._session_id,
                options=build_permission_options(),
                tool_call=build_permission_tool_call(payload),
            )
        except Exception:
            await PermissionNext.reply(payload.id, "reject")
            return

        await apply_permission_response(payload.id, response)

    async def _handle_plan_exit_permission(self, payload: PermissionAskedPayload) -> None:
        try:
            response = await self._client.request_permission(
                session_id=self._session_id,
                options=build_plan_exit_permission_options(),
                tool_call=build_permission_tool_call(payload),
            )
        except Exception:
            await PermissionNext.reply(payload.id, "reject")
            return

        outcome = getattr(response, "outcome", None)
        if getattr(outcome, "outcome", None) == "cancelled":
            await PermissionNext.reply(payload.id, "reject")
            return

        option_id = getattr(outcome, "option_id", None)
        permission_mode: PermissionMode | None = None
        if option_id == "bypassPermissions":
            permission_mode = "bypass"
        elif option_id == "acceptEdits":
            permission_mode = "allow_once"
        elif option_id == "default":
            permission_mode = "ask"
        elif option_id == "plan":
            await PermissionNext.reply(payload.id, "reject")
            return

        if permission_mode is None:
            await PermissionNext.reply(payload.id, "reject")
            return

        if self._on_mode_change is not None:
            await self._on_mode_change("build")
        if self._on_permission_mode_change is not None:
            await self._on_permission_mode_change(permission_mode)
        await PermissionNext.reply(payload.id, "once")

    async def _on_session_error(self, msg: Any) -> None:
        payload: SessionErrorPayload = msg.payload
        if payload.session_id != self._session_id:
            return
        if self._state.visible_output_emitted:
            return
        message = str(payload.error.get("message") or payload.error.get("name") or "Session error")
        self._state.visible_output_emitted = True
        await self._emit_update(acp.update_agent_message_text(message))

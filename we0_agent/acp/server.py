from __future__ import annotations

import asyncio
import inspect
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import acp
from acp.connection import StreamEvent
from acp.exceptions import RequestError
from acp.schema import (
    AudioContentBlock,
    AuthenticateResponse,
    AgentCapabilities,
    AvailableCommandsUpdate,
    BlobResourceContents,
    ClientCapabilities,
    CurrentModeUpdate,
    EmbeddedResourceContentBlock,
    ForkSessionResponse,
    ImageContentBlock,
    Implementation,
    InitializeResponse,
    ListSessionsResponse,
    LoadSessionResponse,
    McpCapabilities,
    NewSessionResponse,
    PromptCapabilities,
    PromptResponse,
    ResourceContentBlock,
    ResumeSessionResponse,
    SessionCapabilities,
    SessionForkCapabilities,
    SessionListCapabilities,
    SessionModeState,
    SessionModelState,
    SessionConfigOption,
    PlanEntry,
    SessionResumeCapabilities,
    SessionInfo,
    SetSessionConfigOptionResponse,
    SetSessionModeResponse,
    SetSessionModelResponse,
    TextContentBlock,
    TextResourceContents,
)
from loguru import logger

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.bus_message import SessionInfo as RuntimeSessionInfo
from we0_agent.core.commands import CommandSpec, CommandTemplateRenderer, ModelReferenceParser
from we0_agent.core.session.message import AssistantMessage, MessageModel
from we0_agent.core.session.message import FilePart, ReasoningPart, TextPart, ToolPart, UserMessage
from we0_agent.core.session.compaction import ManualCompactionGate
from we0_agent.core.session.session import MessageWithParts, Session
from we0_agent.core.session.session_config import SessionConfig, SessionProjectRootResolver
from we0_agent.core.team.message_visibility import TeamMessageVisibility
from we0_agent.core.team.runtime import TeamRuntimeRecovery
from . import runtime
from .client_tools import has_client_tool_overrides, normalize_client_capabilities
from .commands import (
    build_available_commands,
    build_compaction_parts,
    build_init_prompt,
    build_mode_summary,
    build_model_summary,
    build_permission_mode_summary,
    build_reasoning_visibility_summary,
    build_thinking_summary,
    build_usage_updates_summary,
    command_help_text,
    parse_command_prompt,
    parse_skill_prompt,
)
from .config_options import ACPConfigState, apply_config_option, build_config_option_update, build_config_options
from .config_options import PermissionMode
from .global_session_list import delete_session_global, list_all_sessions_global
from .helpers import content_block_from_file_part
from .helpers import iso_from_millis, project_version, render_message_error, tool_call_snapshot
from .mcp_adapter import bind_session_mcp_servers, bind_session_overlay
from .models import DemoSession, McpServer, PromptBlock, PromptTurnRuntimeResult
from .plan_updates import build_plan_update
from .prompt_parts import prompt_blocks_to_parts
from .types import ClientSessionUpdate
from .usage import build_prompt_usage

LIST_SESSIONS_PAGE_SIZE = 50

_TEAM_MESSAGE_BLOCK_RE = re.compile(
    r"<teammate-message(?P<attrs>[^>]*)>\s*(?P<body>.*?)\s*</teammate-message>",
    re.DOTALL,
)
_TEAM_MESSAGE_ATTR_RE = re.compile(r'(\w+)="([^"]*)"')


def _render_team_message_blocks(raw_text: str) -> list[str]:
    matches = list(_TEAM_MESSAGE_BLOCK_RE.finditer(raw_text))
    if not matches:
        text = raw_text.strip()
        return [text] if text else []

    rendered: list[str] = []
    for match in matches:
        attrs = dict(_TEAM_MESSAGE_ATTR_RE.findall(match.group("attrs")))
        teammate_id = attrs.get("teammate_id", "teammate").strip() or "teammate"
        summary = attrs.get("summary", "").strip()
        header = f"@{teammate_id}"
        if summary:
            header += f" · {summary}"
        body = match.group("body").strip()
        rendered.append("\n".join(part for part in [header, body] if part))
    return rendered


def _prompt_block_summary(block: PromptBlock) -> dict[str, Any]:
    if isinstance(block, TextContentBlock):
        return {"type": "text", "text_len": len(block.text)}
    if isinstance(block, ResourceContentBlock):
        return {
            "type": "resource_link",
            "uri": block.uri,
            "mime": block.mime_type,
            "name": block.name or block.title,
        }
    if isinstance(block, EmbeddedResourceContentBlock):
        resource = block.resource
        if isinstance(resource, TextResourceContents):
            return {
                "type": "resource",
                "resource_kind": "text",
                "uri": resource.uri,
                "mime": resource.mime_type,
                "text_len": len(resource.text),
            }
        if isinstance(resource, BlobResourceContents):
            return {
                "type": "resource",
                "resource_kind": "blob",
                "uri": resource.uri,
                "mime": resource.mime_type,
                "blob_len": len(resource.blob),
            }
    if isinstance(block, ImageContentBlock):
        return {
            "type": "image",
            "uri": block.uri,
            "mime": block.mime_type,
            "data_len": len(block.data),
        }
    if isinstance(block, AudioContentBlock):
        return {
            "type": "audio",
            "mime": block.mime_type,
            "data_len": len(block.data),
        }
    return {"type": type(block).__name__}


class ACPServer(acp.Agent):
    """ACP agent backed by the existing Session/Bus runtime."""

    def __init__(self, *, response_delay_seconds: float = 0.05) -> None:
        # Kept for backwards compatibility with the earlier demo entrypoint.
        self._response_delay_seconds = max(0.0, response_delay_seconds)
        self._sessions: dict[str, DemoSession] = {}
        self._client: acp.Client | None = None
        self._client_capabilities: ClientCapabilities = ClientCapabilities()

    def on_connect(self, conn: acp.Client) -> None:
        self._client = conn

    async def initialize(
            self,
            protocol_version: int,
            client_capabilities: Any | None = None,
            client_info: Any | None = None,
            **kwargs: Any,
    ) -> InitializeResponse:
        if protocol_version != acp.PROTOCOL_VERSION:
            raise RequestError.invalid_params({"protocolVersion": protocol_version})
        self._client_capabilities = normalize_client_capabilities(client_capabilities)
        return InitializeResponse(
            protocol_version=acp.PROTOCOL_VERSION,
            agent_info=Implementation(name="we0-agent", version=project_version()),
            agent_capabilities=AgentCapabilities(
                load_session=True,
                mcp_capabilities=McpCapabilities(http=True, sse=True),
                prompt_capabilities=PromptCapabilities(
                    embedded_context=True,
                    image=True,
                    audio=True,
                ),
                session_capabilities=SessionCapabilities(
                    fork=SessionForkCapabilities(),
                    list=SessionListCapabilities(),
                    resume=SessionResumeCapabilities(),
                ),
            ),
            auth_methods=[],
        )

    async def new_session(
            self,
            cwd: str,
            mcp_servers: list[McpServer] | None = None,
            **kwargs: Any,
    ) -> NewSessionResponse:
        self._validate_cwd(cwd)
        info = await self._run_in_project(cwd, self._create_runtime_session_info)
        runtime_config = await self._run_in_project(
            cwd,
            lambda session_id=info.id: self._load_runtime_session_config(session_id),
        )
        current_mode_id = await self._run_in_project(cwd, self._default_session_mode_id)
        effective_mcp_servers = self._effective_mcp_servers(info.id, mcp_servers)
        await self._configure_session_mcp(info.id, info.directory, effective_mcp_servers)
        self._remember_session(
            info=info,
            model=runtime_config.model,
            thinking_enabled=runtime_config.thinking_enabled,
            mode_id=current_mode_id,
            mcp_servers=effective_mcp_servers,
            config=self._acp_config_from_session_config(runtime_config),
        )
        config_options, model_state, mode_state = await self._session_state_payload(self._sessions[info.id])
        self._schedule_session_setup_updates(info.id)
        return NewSessionResponse(
            session_id=info.id,
            config_options=config_options,
            models=model_state,
            modes=mode_state,
        )

    async def load_session(
            self,
            cwd: str,
            session_id: str,
            mcp_servers: list[McpServer] | None = None,
            **kwargs: Any,
    ) -> LoadSessionResponse | None:
        if not session_id:
            raise RequestError.invalid_params({"sessionId": session_id})
        self._validate_cwd(cwd)

        info = await self._run_in_project(cwd, lambda: self._get_runtime_session_info(session_id))
        if info is None:
            return None
        runtime_config = await self._run_in_project(
            cwd,
            lambda resolved_session_id=session_id: self._load_runtime_session_config(resolved_session_id),
        )
        current_mode_id = await self._effective_session_mode(info.directory, session_id)
        effective_mcp_servers = self._effective_mcp_servers(session_id, mcp_servers)
        await self._configure_session_mcp(session_id, info.directory, effective_mcp_servers)
        self._remember_session(
            info=info,
            model=runtime_config.model,
            thinking_enabled=runtime_config.thinking_enabled,
            mode_id=current_mode_id,
            mcp_servers=effective_mcp_servers,
            config=self._acp_config_from_session_config(runtime_config),
        )
        try:
            await self._run_in_project(cwd, lambda: TeamRuntimeRecovery.recover_for_session(info.id))
        except Exception:
            logger.exception("[ACP] failed to recover team runtime for session={}", info.id)
        await self._replay_session_history(self._sessions[info.id])
        config_options, model_state, mode_state = await self._session_state_payload(self._sessions[info.id])
        self._schedule_session_setup_updates(info.id)
        return LoadSessionResponse(
            config_options=config_options,
            models=model_state,
            modes=mode_state,
        )

    async def list_sessions(
            self,
            cursor: str | None = None,
            cwd: str | None = None,
            **kwargs: Any,
    ) -> ListSessionsResponse:
        sessions = await self._list_client_sessions(cwd=cwd)
        offset = self._list_sessions_offset(cursor)
        page = sessions[offset:offset + LIST_SESSIONS_PAGE_SIZE]
        next_cursor = None
        if offset + LIST_SESSIONS_PAGE_SIZE < len(sessions):
            next_cursor = str(offset + LIST_SESSIONS_PAGE_SIZE)
        return ListSessionsResponse(sessions=page, next_cursor=next_cursor)

    async def set_session_mode(
            self,
            mode_id: str,
            session_id: str,
            **kwargs: Any,
    ) -> SetSessionModeResponse | None:
        session = self._require_session(session_id)
        if not mode_id:
            raise RequestError.invalid_params({"sessionId": session_id, "modeId": mode_id})

        valid_modes = await self._run_in_project(session.cwd, self._list_session_modes)
        if mode_id not in {mode.id for mode in valid_modes}:
            raise RequestError.invalid_params({
                "sessionId": session_id,
                "modeId": mode_id,
                "reason": "unknown mode",
            })

        session.mode_id = mode_id
        await self._send_mode_update(session)
        await self._send_available_commands_update(session)
        await self._send_config_options_update(session)
        return SetSessionModeResponse()

    async def set_session_model(
            self,
            model_id: str,
            session_id: str,
            **kwargs: Any,
    ) -> SetSessionModelResponse | None:
        session = self._require_session(session_id)
        try:
            session.model = await self._run_in_project(
                session.cwd,
                lambda: self._resolve_message_model(model_id),
            )
        except KeyError as exc:
            raise RequestError.invalid_params({
                "sessionId": session_id,
                "modelId": model_id,
                "reason": str(exc),
            }) from exc
        await self._run_in_project(
            session.cwd,
            lambda current_model=session.model: Session.set_model(session_id, current_model),
        )
        await self._refresh_project_runtime_state(session.cwd)
        return SetSessionModelResponse()

    async def set_config_option(
            self,
            config_id: str,
            session_id: str,
            value: str,
            **kwargs: Any,
    ) -> SetSessionConfigOptionResponse | None:
        session = self._require_session(session_id)
        if config_id == "mode":
            await self.set_session_mode(mode_id=value, session_id=session_id, **kwargs)
            return SetSessionConfigOptionResponse(
                config_options=await self._session_config_options(session),
            )

        if config_id == "model":
            await self.set_session_model(model_id=value, session_id=session_id, **kwargs)
            return SetSessionConfigOptionResponse(
                config_options=await self._session_config_options(session),
            )

        if config_id == "thinking_mode":
            if value not in {"on", "off"}:
                raise RequestError.invalid_params({
                    "sessionId": session_id,
                    "configId": config_id,
                    "value": value,
                    "reason": "thinking_mode must be one of: on, off",
                })
            session.thinking_enabled = value == "on"
            await self._run_in_project(
                session.cwd,
                lambda enabled=session.thinking_enabled: Session.set_thinking_enabled(session_id, enabled),
            )
            await self._refresh_project_runtime_state(session.cwd)
            return SetSessionConfigOptionResponse(
                config_options=await self._session_config_options(session),
            )

        try:
            session.config = apply_config_option(session.config, config_id, value)
        except ValueError as exc:
            raise RequestError.invalid_params({
                "sessionId": session_id,
                "configId": config_id,
                "value": value,
                "reason": str(exc),
            }) from exc

        if config_id == "permission_mode":
            await self._run_in_project(
                session.cwd,
                lambda permission_mode=session.config.permission_mode: Session.set_permission_mode(
                    session_id,
                    permission_mode,
                ),
            )
        elif config_id == "reasoning_visibility":
            await self._run_in_project(
                session.cwd,
                lambda reasoning_visibility=session.config.reasoning_visibility: Session.set_reasoning_visibility(
                    session_id,
                    reasoning_visibility,
                ),
            )
        elif config_id == "usage_updates":
            await self._run_in_project(
                session.cwd,
                lambda usage_updates=session.config.usage_updates: Session.set_usage_updates(
                    session_id,
                    usage_updates,
                ),
            )

        await self._refresh_project_runtime_state(session.cwd)

        return SetSessionConfigOptionResponse(
            config_options=await self._session_config_options(session),
        )

    async def authenticate(self, method_id: str, **kwargs: Any) -> AuthenticateResponse | None:
        return None

    async def prompt(
            self,
            prompt: list[PromptBlock],
            session_id: str,
            **kwargs: Any,
    ) -> PromptResponse:
        session = self._require_session(session_id)
        if session.active_prompt is not None and not session.active_prompt.done():
            raise RequestError.invalid_params(
                {"sessionId": session_id, "reason": "session is already processing a prompt"})

        task = asyncio.current_task()
        if task is None:
            raise RequestError.internal_error({"reason": "prompt must run inside an asyncio task"})

        session.active_prompt = task
        try:
            logger.info(
                "[ACP] prompt session={} blocks={}",
                session_id,
                [_prompt_block_summary(block) for block in prompt],
            )
            if command_call := parse_command_prompt(prompt, cwd=session.cwd):
                command, args = command_call
                return await self._run_command(session, command, args)
            if skill_call := parse_skill_prompt(prompt):
                skill_name, skill_args = skill_call
                return await self._run_skill(session, skill_name, skill_args)
            return await self._run_prompt_turn(session, prompt)
        finally:
            session.active_prompt = None

    async def cancel(self, session_id: str, **kwargs: Any) -> None:
        session = self._sessions.get(session_id)
        if session is None:
            return
        await self._run_in_project(session.cwd, lambda: self._cancel_runtime_session(session_id))

    async def fork_session(
            self,
            cwd: str,
            session_id: str,
            mcp_servers: list[McpServer] | None = None,
            **kwargs: Any,
    ) -> ForkSessionResponse:
        if not session_id:
            raise RequestError.invalid_params({"sessionId": session_id})
        self._validate_cwd(cwd)

        parent_info = await self._run_in_project(cwd, lambda: self._get_runtime_session_info(session_id))
        if parent_info is None:
            raise RequestError.resource_not_found(f"session:{session_id}")

        child_info = await self._run_in_project(
            cwd,
            lambda info=parent_info: self._create_runtime_fork_session_info(info),
        )
        child_runtime_config = await self._run_in_project(
            cwd,
            lambda child_session_id=child_info.id: self._load_runtime_session_config(child_session_id),
        )
        current_mode_id = await self._effective_session_mode(parent_info.directory, session_id)
        effective_mcp_servers = self._effective_mcp_servers(session_id, mcp_servers)
        await self._configure_session_mcp(child_info.id, child_info.directory, effective_mcp_servers)

        self._remember_session(
            info=child_info,
            model=child_runtime_config.model,
            thinking_enabled=child_runtime_config.thinking_enabled,
            mode_id=current_mode_id,
            mcp_servers=effective_mcp_servers,
            config=self._acp_config_from_session_config(child_runtime_config),
        )
        config_options, model_state, mode_state = await self._session_state_payload(self._sessions[child_info.id])
        self._schedule_session_setup_updates(child_info.id)
        return ForkSessionResponse(
            session_id=child_info.id,
            config_options=config_options,
            models=model_state,
            modes=mode_state,
        )

    async def resume_session(
            self,
            cwd: str,
            session_id: str,
            mcp_servers: list[McpServer] | None = None,
            **kwargs: Any,
    ) -> ResumeSessionResponse:
        loaded = await self.load_session(cwd=cwd, session_id=session_id, mcp_servers=mcp_servers, **kwargs)
        if loaded is None:
            raise RequestError.resource_not_found(f"session:{session_id}")
        return ResumeSessionResponse(
            config_options=loaded.config_options,
            models=loaded.models,
            modes=loaded.modes,
        )

    async def ext_method(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "ext/reloadProviders":
            return await self._reload_providers()
        if method == "ext/deleteSession":
            return await self._delete_session_ext(params)
        raise RequestError.method_not_found(method)

    async def _delete_session_ext(self, params: dict[str, Any]) -> dict[str, Any]:
        session_id = params.get("sessionId", "")
        if not session_id:
            raise RequestError.invalid_params({"sessionId": session_id})
        deleted = await delete_session_global(session_id)
        self._sessions.pop(session_id, None)
        return {"ok": deleted}

    async def _reload_providers(self) -> dict[str, Any]:
        from we0_agent.core.provider.model_provider import model_card_manager
        from we0_agent.common.domain.entities.model_card import clear_model_info_cache
        from we0_agent.core.provider.shared_config import ProviderConfigStore, ProviderRuntimeStore

        clear_model_info_cache()
        ProviderConfigStore.clear_cache()
        ProviderRuntimeStore.clear_cache()
        ok = model_card_manager.reload_from_shared_config()
        provider_ids = list(model_card_manager.providers.keys())
        logger.info("ext/reloadProviders: %d providers loaded", len(provider_ids))
        return {"ok": ok, "providers": provider_ids}

    async def ext_notification(self, method: str, params: dict[str, Any]) -> None:
        return None

    def _validate_cwd(self, cwd: str) -> None:
        if not cwd:
            raise RequestError.invalid_params({"cwd": cwd})
        if not Path(cwd).is_absolute():
            raise RequestError.invalid_params({"cwd": cwd, "reason": "cwd must be an absolute path"})

    def _list_sessions_offset(self, cursor: str | None) -> int:
        if cursor is None:
            return 0
        try:
            offset = int(cursor)
        except ValueError as exc:
            raise RequestError.invalid_params(
                {"cursor": cursor, "reason": "cursor must be a non-negative integer"}) from exc
        if offset < 0:
            raise RequestError.invalid_params({"cursor": cursor, "reason": "cursor must be a non-negative integer"})
        return offset

    def _require_session(self, session_id: str) -> DemoSession:
        if not session_id:
            raise RequestError.invalid_params({"sessionId": session_id})
        session = self._sessions.get(session_id)
        if session is None:
            raise RequestError.invalid_params({"sessionId": session_id, "reason": "unknown session"})
        return session

    def _remember_session(
            self,
            *,
            info: RuntimeSessionInfo,
            model: MessageModel,
            thinking_enabled: bool,
            mode_id: str,
            mcp_servers: list[McpServer],
            config: ACPConfigState | None = None,
    ) -> None:
        existing = self._sessions.get(info.id)
        self._sessions[info.id] = DemoSession(
            session_id=info.id,
            cwd=info.directory,
            model=model,
            thinking_enabled=existing.thinking_enabled if existing is not None else thinking_enabled,
            mode_id=existing.mode_id if existing is not None else mode_id,
            accumulated_cost=existing.accumulated_cost if existing is not None else 0.0,
            config=existing.config if existing is not None else (
                config.model_copy(deep=True) if config is not None else ACPConfigState()),
            mcp_servers=list(mcp_servers),
        )

    def _effective_mcp_servers(
            self,
            session_id: str,
            mcp_servers: list[McpServer] | None,
    ) -> list[McpServer]:
        if mcp_servers is not None:
            return list(mcp_servers)

        existing = self._sessions.get(session_id)
        return list(existing.mcp_servers) if existing is not None else []

    async def _effective_session_mode(self, cwd: str, session_id: str) -> str:
        existing = self._sessions.get(session_id)
        if existing is not None:
            return existing.mode_id

        try:
            return await self._run_in_project(
                cwd,
                lambda: self._get_runtime_session_mode_id(session_id),
            )
        except Exception:
            return await self._run_in_project(cwd, self._default_session_mode_id)

    def _client_session_info(self, info: RuntimeSessionInfo) -> SessionInfo:
        return SessionInfo(
            session_id=info.id,
            cwd=info.directory,
            title=Session.display_label(name=info.name, title=info.title, session_id=info.id),
            updated_at=iso_from_millis(info.time.updated),
        )

    async def _list_client_sessions(self, *, cwd: str | None) -> list[SessionInfo]:
        if cwd is not None:
            self._validate_cwd(cwd)
            infos = await self._run_in_project(cwd, self._list_runtime_sessions)
            return [self._client_session_info(info) for info in infos]

        return await list_all_sessions_global()

    async def _run_prompt_turn(self, session: DemoSession, prompt: list[PromptBlock]) -> PromptResponse:
        if self._client is None:
            raise RequestError.internal_error({"reason": "client connection is not ready"})

        runtime_result = await self._run_in_project(
            session.cwd,
            lambda: self._run_runtime_prompt_turn(session, prompt),
        )
        return await self._prompt_response_from_runtime_result(session, runtime_result)

    async def _prompt_response_from_runtime_result(
            self,
            session: DemoSession,
            runtime_result: PromptTurnRuntimeResult,
    ) -> PromptResponse:
        result = runtime_result.result
        mode_changed = False
        stop_reason: str = "end_turn"
        usage = None
        if result is not None and isinstance(result.info, AssistantMessage):
            session.accumulated_cost += float(result.info.cost or 0.0)
            usage = build_prompt_usage(result.info)
            if (
                    result.info.agent
                    and result.info.agent != session.mode_id
                    and await self._run_in_project(
                session.cwd,
                lambda agent_name=result.info.agent: self._is_session_mode_id(agent_name),
            )
            ):
                session.mode_id = result.info.agent
                mode_changed = True
                await self._send_mode_update(session)
                await self._send_available_commands_update(session)
            if result.info.error is not None and result.info.error.name == "MessageAbortedError":
                return PromptResponse(stop_reason="cancelled", usage=usage)
            if (result.info.finish or "").lower() == "length":
                stop_reason = "max_tokens"
            rendered_error = render_message_error(result.info.error)
            if rendered_error and not runtime_result.visible_output_emitted:
                await self._send_session_update(session.session_id, acp.update_agent_message_text(rendered_error))

        if mode_changed:
            await self._send_config_options_update(session)

        return PromptResponse(stop_reason=stop_reason, usage=usage)

    async def _run_command(
            self,
            session: DemoSession,
            command: CommandSpec,
            args: str,
    ) -> PromptResponse:
        command_name = f"/{command.name}"
        if command.kind == "markdown":
            rendered = await CommandTemplateRenderer.render(command, args, cwd=session.cwd)
            model_override = ModelReferenceParser.parse(command.model)
            runtime_result = await self._run_in_project(
                session.cwd,
                lambda rendered_prompt=rendered, agent_override=command.agent, model_override=model_override: (
                    self._run_runtime_prompt_turn(
                        session,
                        [acp.text_block(rendered_prompt)],
                        agent_override=agent_override,
                        model_override=model_override,
                    )
                ),
            )
            return await self._prompt_response_from_runtime_result(session, runtime_result)

        if command.name == "help":
            await self._send_session_update(
                session.session_id,
                acp.update_agent_message_text(command_help_text(session.cwd)),
            )
            return PromptResponse(stop_reason="end_turn")

        if command.name == "mode":
            requested_mode = args.strip()
            if requested_mode:
                await self.set_session_mode(session_id=session.session_id, mode_id=requested_mode)
                await self._send_session_update(
                    session.session_id,
                    acp.update_agent_message_text(f"Switched to mode `{requested_mode}`."),
                )
            else:
                mode_state = await self._run_in_project(
                    session.cwd,
                    lambda: self._session_mode_state(session.mode_id),
                )
                await self._send_session_update(
                    session.session_id,
                    acp.update_agent_message_text(build_mode_summary(mode_state)),
                )
            return PromptResponse(stop_reason="end_turn")

        if command.name == "model":
            requested_model = args.strip()
            if requested_model:
                await self.set_session_model(session_id=session.session_id, model_id=requested_model)
                await self._send_session_update(
                    session.session_id,
                    acp.update_agent_message_text(f"Switched to model `{requested_model}`."),
                )
            else:
                await self._send_session_update(
                    session.session_id,
                    acp.update_agent_message_text(
                        build_model_summary(self._session_model_state(session.model))
                    ),
                )
            return PromptResponse(stop_reason="end_turn")

        if command.name == "thinking":
            requested_value = args.strip().lower()
            if not requested_value:
                await self._send_session_update(
                    session.session_id,
                    acp.update_agent_message_text(build_thinking_summary(session.thinking_enabled)),
                )
                return PromptResponse(stop_reason="end_turn")
            if requested_value not in {"on", "off"}:
                raise RequestError.invalid_params({
                    "sessionId": session.session_id,
                    "command": command_name,
                    "reason": "thinking must be one of: on, off",
                })
            session.thinking_enabled = requested_value == "on"
            await self._run_in_project(
                session.cwd,
                lambda enabled=session.thinking_enabled: Session.set_thinking_enabled(
                    session.session_id,
                    enabled,
                ),
            )
            await self._refresh_project_runtime_state(session.cwd)
            await self._send_session_update(
                session.session_id,
                acp.update_agent_message_text(
                    f"Switched thinking mode to `{requested_value}`."
                ),
            )
            return PromptResponse(stop_reason="end_turn")

        if command.name == "permission-mode":
            requested_value = args.strip().lower()
            if not requested_value:
                await self._send_session_update(
                    session.session_id,
                    acp.update_agent_message_text(
                        build_permission_mode_summary(session.config.permission_mode)
                    ),
                )
                return PromptResponse(stop_reason="end_turn")
            if requested_value not in {"ask", "allow_once", "bypass", "reject"}:
                raise RequestError.invalid_params({
                    "sessionId": session.session_id,
                    "command": command_name,
                    "reason": "permission-mode must be one of: ask, allow_once, bypass, reject",
                })
            await self.set_config_option(
                config_id="permission_mode",
                session_id=session.session_id,
                value=requested_value,
            )
            await self._send_session_update(
                session.session_id,
                acp.update_agent_message_text(
                    f"Switched permission mode to `{requested_value}`."
                ),
            )
            return PromptResponse(stop_reason="end_turn")

        if command.name == "reasoning-visibility":
            requested_value = args.strip().lower()
            if not requested_value:
                await self._send_session_update(
                    session.session_id,
                    acp.update_agent_message_text(
                        build_reasoning_visibility_summary(session.config.reasoning_visibility)
                    ),
                )
                return PromptResponse(stop_reason="end_turn")
            if requested_value not in {"show", "hide"}:
                raise RequestError.invalid_params({
                    "sessionId": session.session_id,
                    "command": command_name,
                    "reason": "reasoning-visibility must be one of: show, hide",
                })
            await self.set_config_option(
                config_id="reasoning_visibility",
                session_id=session.session_id,
                value=requested_value,
            )
            await self._send_session_update(
                session.session_id,
                acp.update_agent_message_text(
                    f"Switched reasoning visibility to `{requested_value}`."
                ),
            )
            return PromptResponse(stop_reason="end_turn")

        if command.name == "usage-updates":
            requested_value = args.strip().lower()
            if not requested_value:
                await self._send_session_update(
                    session.session_id,
                    acp.update_agent_message_text(
                        build_usage_updates_summary(session.config.usage_updates)
                    ),
                )
                return PromptResponse(stop_reason="end_turn")
            if requested_value not in {"on", "off"}:
                raise RequestError.invalid_params({
                    "sessionId": session.session_id,
                    "command": command_name,
                    "reason": "usage-updates must be one of: on, off",
                })
            await self.set_config_option(
                config_id="usage_updates",
                session_id=session.session_id,
                value=requested_value,
            )
            await self._send_session_update(
                session.session_id,
                acp.update_agent_message_text(
                    f"Switched usage updates to `{requested_value}`."
                ),
            )
            return PromptResponse(stop_reason="end_turn")

        if command.name == "compact":
            decision = await self._run_in_project(
                session.cwd,
                lambda: ManualCompactionGate.decision(session.session_id),
            )
            if decision is not None:
                await self._send_session_update(
                    session.session_id,
                    acp.update_agent_message_text(decision.message),
                )
                return PromptResponse(stop_reason="end_turn")
            runtime_result = await self._run_in_project(
                session.cwd,
                lambda: self._run_runtime_parts_prompt_turn(
                    session,
                    build_compaction_parts(args),
                ),
            )
            return await self._prompt_response_from_runtime_result(session, runtime_result)

        if command.name == "init":
            runtime_result = await self._run_in_project(
                session.cwd,
                lambda: self._run_runtime_prompt_turn(
                    session,
                    build_init_prompt(args),
                    agent_override="build",
                ),
            )
            return await self._prompt_response_from_runtime_result(session, runtime_result)

        if command.name == "todos":
            await self._send_session_update(
                session.session_id,
                acp.update_agent_message_text(
                    await self._run_in_project(
                        session.cwd,
                        lambda: self._session_todo_summary(session.session_id),
                    )
                ),
            )
            return PromptResponse(stop_reason="end_turn")

        raise RequestError.invalid_params({"sessionId": session.session_id, "command": command_name})

    async def _run_skill(
            self,
            session: DemoSession,
            skill_name: str,
            args: str,
    ) -> PromptResponse:
        import aiofiles
        from we0_agent.core.skills.skills_scanner import skill_scanner
        from we0_agent.core.utils.markdown_frontmatter import MarkdownFrontmatterParser

        skill_card = await skill_scanner.resolve_skill(skill_name)
        if skill_card is None:
            await self._send_session_update(
                session.session_id,
                acp.update_agent_message_text(f'Unknown skill "/{skill_name}".'),
            )
            return PromptResponse(stop_reason="end_turn")

        async with aiofiles.open(skill_card.location, mode="r") as f:
            content = await f.read()
        body = MarkdownFrontmatterParser.parse(content, require_frontmatter=True).body

        rendered = await CommandTemplateRenderer.render(
            CommandSpec(
                name=skill_card.name,
                kind="markdown",
                surfaces=frozenset({"tui", "acp"}),
                description=skill_card.description,
                template=body,
            ),
            args,
            cwd=session.cwd,
        )

        runtime_result = await self._run_in_project(
            session.cwd,
            lambda rendered_prompt=rendered: self._run_runtime_prompt_turn(
                session,
                [acp.text_block(rendered_prompt)],
            ),
        )
        return await self._prompt_response_from_runtime_result(session, runtime_result)

    async def _send_session_update(self, session_id: str, update: ClientSessionUpdate) -> None:
        if self._client is None:
            raise RequestError.internal_error({"reason": "client connection is not ready"})
        await self._client.session_update(session_id=session_id, update=update)

    async def _replay_session_history(self, session: DemoSession) -> None:
        if self._client is None:
            return

        try:
            history = await self._run_in_project(
                session.cwd,
                lambda: self._stream_runtime_session_messages(session.session_id),
            )
        except Exception as exc:
            logger.warning(
                "ACP load history replay skipped for session {}: {}",
                session.session_id,
                exc,
            )
            return
        team_message_turn_ids = TeamMessageVisibility.collect_turn_ids(history)
        for message in history:
            await self._replay_message(
                message,
                session=session,
                team_message_turn_ids=team_message_turn_ids,
            )

    async def _replay_message(
            self,
            message: MessageWithParts,
            *,
            session: DemoSession,
            team_message_turn_ids: set[str],
    ) -> None:
        info = message.info
        if isinstance(info, UserMessage):
            for part in message.parts:
                if isinstance(part, TextPart):
                    if part.ignored or not part.text:
                        continue
                    if part.synthetic:
                        if (part.metadata or {}).get("source") != "team_message":
                            continue
                        for block in _render_team_message_blocks(part.text):
                            await self._send_session_update(
                                session.session_id,
                                acp.update_user_message(acp.text_block(block)),
                            )
                        continue
                    await self._send_session_update(
                        session.session_id,
                        acp.update_user_message(acp.text_block(part.text)),
                    )
                    continue
                if isinstance(part, FilePart):
                    content_block = content_block_from_file_part(part)
                    if content_block is None:
                        continue
                    await self._send_session_update(
                        session.session_id,
                        acp.update_user_message(content_block),
                    )
            return

        if not isinstance(info, AssistantMessage):
            return

        suppress_assistant_text = TeamMessageVisibility.is_team_message_reply(
            message,
            team_message_turn_ids,
        )
        emitted_visible_output = False
        for part in message.parts:
            if isinstance(part, TextPart):
                if part.ignored or not part.text:
                    continue
                if suppress_assistant_text:
                    continue
                emitted_visible_output = True
                await self._send_session_update(session.session_id, acp.update_agent_message_text(part.text))
                continue
            if isinstance(part, ReasoningPart):
                if session.config.reasoning_visibility != "show" or not part.text:
                    continue
                if suppress_assistant_text:
                    continue
                emitted_visible_output = True
                await self._send_session_update(session.session_id, acp.update_agent_thought_text(part.text))
                continue
            if isinstance(part, ToolPart):
                if part.tool == Constants.ToolNames.TODO_WRITE:
                    continue
                snapshot = tool_call_snapshot(part)
                if snapshot is None:
                    continue
                if snapshot["status"] in {"completed", "failed"}:
                    emitted_visible_output = True
                await self._send_session_update(
                    session.session_id,
                    acp.start_tool_call(
                        tool_call_id=part.call_id,
                        title=snapshot["title"],
                        kind=snapshot["kind"],
                        status=snapshot["status"],
                        locations=snapshot["locations"],
                        raw_input=snapshot["raw_input"],
                        raw_output=snapshot["raw_output"],
                        content=snapshot["content"],
                    ),
                )

        rendered_error = render_message_error(info.error)
        if rendered_error and not emitted_visible_output:
            await self._send_session_update(session.session_id, acp.update_agent_message_text(rendered_error))

    async def _configure_session_mcp(self, session_id: str, cwd: str, servers: list[McpServer]) -> None:
        try:
            if self._client is not None and has_client_tool_overrides(self._client_capabilities):
                await bind_session_overlay(
                    session_id=session_id,
                    cwd=cwd,
                    servers=servers,
                    client=self._client,
                    client_capabilities=self._client_capabilities,
                )
            else:
                await bind_session_mcp_servers(session_id, servers)
        except ValueError as exc:
            raise RequestError.invalid_params({"sessionId": session_id, "mcpServers": str(exc)}) from exc

    async def _send_session_setup_updates(self, session: DemoSession) -> None:
        await self._send_mode_update(session)
        await self._send_available_commands_update(session)
        await self._send_plan_update(session)

    def _schedule_session_setup_updates(self, session_id: str) -> None:
        async def _runner() -> None:
            session = self._sessions.get(session_id)
            if session is None:
                return
            try:
                await self._send_session_setup_updates(session)
            except Exception as exc:
                logger.warning("ACP session setup updates failed for {}: {}", session_id, exc)

        asyncio.create_task(_runner(), name=f"acp-session-setup-{session_id}")

    async def _send_mode_update(self, session: DemoSession) -> None:
        if self._client is None:
            return
        await self._send_session_update(
            session.session_id,
            CurrentModeUpdate(
                session_update="current_mode_update",
                current_mode_id=session.mode_id,
            ),
        )

    async def _send_available_commands_update(self, session: DemoSession) -> None:
        if self._client is None:
            return
        await self._send_session_update(
            session.session_id,
            AvailableCommandsUpdate(
                session_update="available_commands_update",
                available_commands=build_available_commands(session.cwd),
            ),
        )

    async def _send_config_options_update(self, session: DemoSession) -> None:
        if self._client is None:
            return
        await self._send_session_update(
            session.session_id,
            build_config_option_update(await self._session_config_options(session)),
        )

    async def _broadcast_config_options_update(self) -> None:
        for session in self._sessions.values():
            await self._send_config_options_update(session)

    @staticmethod
    async def _project_scope_key(directory: str) -> str:
        resolved = await SessionProjectRootResolver.resolve(directory)
        if resolved:
            return resolved
        return str(Path(directory).expanduser().resolve())

    async def _refresh_project_runtime_state(self, cwd: str) -> None:
        target_scope = await self._project_scope_key(cwd)
        sessions = list(self._sessions.values())
        session_scopes = await asyncio.gather(
            *(self._project_scope_key(session.cwd) for session in sessions),
        )
        matching_sessions = [
            session
            for session, scope in zip(sessions, session_scopes, strict=False)
            if scope == target_scope
        ]
        if not matching_sessions:
            return

        runtime_config = await self._run_in_project(
            matching_sessions[0].cwd,
            lambda session_id=matching_sessions[0].session_id: self._load_runtime_session_config(session_id),
        )
        resolved_config = self._acp_config_from_session_config(runtime_config)

        for session in matching_sessions:
            session.model = runtime_config.model
            session.thinking_enabled = runtime_config.thinking_enabled
            session.config = resolved_config.model_copy(deep=True)

        for session in matching_sessions:
            await self._send_config_options_update(session)

    async def _send_plan_update(self, session: DemoSession) -> None:
        if self._client is None:
            return
        await self._send_session_update(
            session.session_id,
            build_plan_update(await self._session_plan_entries(session)),
        )

    async def _run_in_project(
            self,
            cwd: str,
            fn: Callable[[], Awaitable[Any] | Any],
    ) -> Any:
        async def _invoke() -> Any:
            result = fn()
            if inspect.isawaitable(result):
                return await result
            return result

        return await runtime.run_in_project(cwd, _invoke, bootstrap=self._bootstrap_project_runtime)

    async def _bootstrap_project_runtime(self) -> None:
        await runtime.bootstrap_project_runtime()

    async def _create_runtime_session(self) -> str:
        return await runtime.create_runtime_session()

    async def _create_runtime_session_info(self) -> RuntimeSessionInfo:
        return await runtime.create_runtime_session_info()

    async def _create_runtime_fork_session_info(self, parent_info: RuntimeSessionInfo) -> RuntimeSessionInfo:
        return await runtime.create_runtime_fork_session_info(parent_info)

    async def _session_exists(self, session_id: str) -> bool:
        return await runtime.session_exists(session_id)

    async def _get_runtime_session_info(self, session_id: str) -> RuntimeSessionInfo | None:
        return await runtime.get_runtime_session_info(session_id)

    async def _list_runtime_sessions(self) -> list[RuntimeSessionInfo]:
        return await runtime.list_runtime_sessions()

    async def _stream_runtime_session_messages(self, session_id: str) -> list[MessageWithParts]:
        return await runtime.stream_runtime_session_messages(session_id)

    async def _cancel_runtime_session(self, session_id: str) -> None:
        runtime.cancel_runtime_session(session_id)

    async def _session_todo_summary(self, session_id: str) -> str:
        return await runtime.session_todo_summary(session_id)

    async def _run_runtime_prompt(
            self,
            session: DemoSession,
            prompt: list[PromptBlock],
            *,
            agent_override: str | None = None,
            model_override: MessageModel | None = None,
    ) -> MessageWithParts | None:
        return await runtime.run_runtime_prompt(
            session,
            prompt,
            model=model_override or session.model,
            prompt_parts_loader=prompt_blocks_to_parts,
            agent_override=agent_override,
        )

    async def _run_runtime_prompt_turn(
            self,
            session: DemoSession,
            prompt: list[PromptBlock],
            *,
            agent_override: str | None = None,
            model_override: MessageModel | None = None,
    ) -> PromptTurnRuntimeResult:
        if self._client is None:
            raise RequestError.internal_error({"reason": "client connection is not ready"})
        return await runtime.run_runtime_prompt_turn(
            client=self._client,
            session=session,
            run_prompt=lambda: self._run_runtime_prompt(
                session,
                prompt,
                agent_override=agent_override,
                model_override=model_override,
            ),
            on_mode_change=lambda mode_id: self._apply_runtime_mode_change(session, mode_id),
            on_permission_mode_change=lambda permission_mode: self._apply_runtime_permission_mode_change(
                session,
                permission_mode,
            ),
        )

    async def _run_runtime_parts_prompt_turn(
            self,
            session: DemoSession,
            parts: list[Any],
            *,
            agent_override: str | None = None,
    ) -> PromptTurnRuntimeResult:
        if self._client is None:
            raise RequestError.internal_error({"reason": "client connection is not ready"})
        return await runtime.run_runtime_prompt_turn(
            client=self._client,
            session=session,
            run_prompt=lambda: runtime.run_runtime_prompt_parts(
                session,
                parts,
                model=session.model,
                agent_override=agent_override,
            ),
            on_mode_change=lambda mode_id: self._apply_runtime_mode_change(session, mode_id),
            on_permission_mode_change=lambda permission_mode: self._apply_runtime_permission_mode_change(
                session,
                permission_mode,
            ),
        )

    async def _apply_runtime_mode_change(self, session: DemoSession, mode_id: str) -> None:
        if session.mode_id == mode_id:
            return
        await self.set_session_mode(session_id=session.session_id, mode_id=mode_id)

    async def _apply_runtime_permission_mode_change(
            self,
            session: DemoSession,
            permission_mode: PermissionMode,
    ) -> None:
        if session.config.permission_mode == permission_mode:
            return
        await self.set_config_option(
            config_id="permission_mode",
            session_id=session.session_id,
            value=permission_mode,
        )

    def _default_message_model(self) -> MessageModel:
        return runtime.default_message_model()

    async def _get_runtime_session_model(self, session_id: str) -> MessageModel | None:
        return await runtime.get_runtime_session_model(session_id)

    async def _load_runtime_session_config(self, session_id: str) -> SessionConfig:
        return await Session.get_config(
            session_id,
            fallback_model=self._default_message_model(),
        )

    @staticmethod
    def _acp_config_from_session_config(config: SessionConfig) -> ACPConfigState:
        return ACPConfigState(
            permission_mode=config.permission_mode,
            reasoning_visibility=config.reasoning_visibility,
            usage_updates=config.usage_updates,
        )

    async def _session_plan_entries(self, session: DemoSession) -> list[PlanEntry]:
        return await self._run_in_project(
            session.cwd,
            lambda: runtime.session_plan_entries(session.session_id),
        )

    async def _default_session_mode_id(self) -> str:
        return await runtime.default_session_mode_id()

    async def _get_runtime_session_mode_id(self, session_id: str) -> str:
        return await runtime.get_runtime_session_mode_id(session_id)

    async def _is_session_mode_id(self, mode_id: str) -> bool:
        return await runtime.is_session_mode_id(mode_id)

    async def _list_session_modes(self) -> list[Any]:
        state = await runtime.session_mode_state(await runtime.default_session_mode_id())
        return list(state.available_modes)

    def _resolve_message_model(self, model_id: str) -> MessageModel:
        return runtime.resolve_message_model(model_id)

    def _session_model_state(self, current_model: MessageModel) -> SessionModelState:
        return runtime.session_model_state(current_model)

    async def _session_mode_state(self, current_mode_id: str) -> SessionModeState:
        return await runtime.session_mode_state(current_mode_id)

    async def _session_state_payload(
            self,
            session: DemoSession,
    ) -> tuple[list[SessionConfigOption], SessionModelState, SessionModeState]:
        model_state = self._session_model_state(session.model)
        mode_state = await self._run_in_project(
            session.cwd,
            lambda: self._session_mode_state(session.mode_id),
        )
        return (
            build_config_options(
                session.config,
                mode_state=mode_state,
                model_state=model_state,
                thinking_enabled=session.thinking_enabled,
            ),
            model_state,
            mode_state,
        )

    async def _session_config_options(self, session: DemoSession) -> list[SessionConfigOption]:
        config_options, _, _ = await self._session_state_payload(session)
        return config_options


DemoACPServer = ACPServer


def _log_stream_event(event: StreamEvent) -> None:
    message = event.message
    method = message.get("method")
    request_id = message.get("id")
    error = message.get("error")

    if isinstance(method, str):
        logger.debug(
            "ACP {} method={} id={}",
            event.direction.value,
            method,
            request_id,
        )
        return

    if error is not None:
        logger.warning(
            "ACP {} response id={} error={}",
            event.direction.value,
            request_id,
            error,
        )
        return

    if "result" in message:
        logger.debug(
            "ACP {} response id={} ok",
            event.direction.value,
            request_id,
        )


async def run_server(*, response_delay_seconds: float = 0.05) -> None:
    await acp.run_agent(
        ACPServer(response_delay_seconds=response_delay_seconds),
        use_unstable_protocol=True,
        observers=[_log_stream_event],
    )

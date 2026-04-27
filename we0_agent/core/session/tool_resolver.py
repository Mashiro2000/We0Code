"""ToolResolver — 工具解析、构建、执行的统一入口

将 prompt.py 中工具相关逻辑集中到此类，职责：
  - supports_feature(): 按 provider family + model features 判断能力
  - resolve():          构建 litellm 工具 schema 列表 + 统一执行函数
"""
from __future__ import annotations

import asyncio
import copy
import re
from typing import Any, Awaitable, Callable, Dict, List, Optional, cast

from fastmcp.server.context import set_context
from fastmcp.tools.function_tool import FunctionTool
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from we0_agent.common.constants.constants import AgentMode, ChannelSource, Constants, ToolAccess
from we0_agent.common.domain.entities.permission import PermissionName
from we0_agent.core.mcp.builtins.agent import build_description
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.mcp.mcp_manager import MCPServerManager
from we0_agent.core.plugins.manager import PluginManager
from we0_agent.core.plugins.types import (
    ToolDefinitionHookInput,
    ToolDefinitionHookOutput,
    ToolExecuteAfterHookInput,
    ToolExecuteAfterHookOutput,
    ToolExecuteBeforeHookInput,
    ToolExecuteBeforeHookOutput,
)
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.deferred_tool_search import DeferredToolSearchCodec, DeferredToolTransport
from we0_agent.core.session.helper.loop_helper import race_abort, truncate_output
from we0_agent.core.session.message import (
    AssistantMessage,
    ToolPart,
    ToolStateRunning,
    UserMessage,
)
from we0_agent.core.session.session import Session
from we0_agent.core.session.tool_activation import ToolActivationManager


# ── 数据结构 ──────────────────────────────────────────────────────────────────

class ToolExecutionResult(BaseModel):
    output: str
    title: str
    metadata: dict
    attachments: Optional[list] = None
    permission_feedbacks: list[str] = Field(default_factory=list)
    # ToolSearch 专用：非空时在 tool_result content 里注入 tool_reference blocks
    tool_references: Optional[list[str]] = None


class ResolvedTools(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    litellm_tools: Optional[List[Dict[str, Any]]]
    execute: Callable[[str, str, dict], Awaitable[ToolExecutionResult]]


# ── ToolResolver ──────────────────────────────────────────────────────────────

class ToolResolver:
    _SELECTION_DESC_MAX_LEN = 200

    @staticmethod
    def _extract_text_and_attachments(
            content_items: list[object] | None,
            *,
            session_id: str,
            message_id: str,
    ) -> tuple[str, list[dict]]:
        text_parts: list[str] = []
        attachments: list[dict] = []
        if not content_items:
            return "", attachments

        from we0_agent.core.session.processor import ascending_id

        for item in content_items:
            if hasattr(item, "text"):
                text_parts.append(str(item.text))
                continue
            if hasattr(item, "data") and hasattr(item, "mimeType"):
                attachments.append({
                    "id": ascending_id("part"),
                    "session_id": session_id,
                    "message_id": message_id,
                    "type": "file",
                    "mime": item.mimeType,
                    "url": f"data:{item.mimeType};base64,{item.data}",
                })
                continue
            if hasattr(item, "resource"):
                resource = item.resource
                if hasattr(resource, "text") and resource.text:
                    text_parts.append(str(resource.text))
                if hasattr(resource, "blob") and resource.blob:
                    mime = getattr(resource, "mimeType", "application/octet-stream") or "application/octet-stream"
                    attachments.append({
                        "id": ascending_id("part"),
                        "session_id": session_id,
                        "message_id": message_id,
                        "type": "file",
                        "mime": mime,
                        "url": f"data:{mime};base64,{resource.blob}",
                        "filename": getattr(resource, "uri", None),
                    })

        return "\n\n".join(text_parts), attachments

    @staticmethod
    def _tool_name(tool: Any) -> str:
        return str(getattr(tool, "name", "") or "").strip()

    @staticmethod
    def _stable_tool_order(tools: List[Any]) -> List[Any]:
        latest_by_name: Dict[str, Any] = {}
        for tool in tools:
            name = ToolResolver._tool_name(tool)
            if not name:
                continue
            latest_by_name[name] = tool
        return [
            latest_by_name[name]
            for name in sorted(latest_by_name, key=str.casefold)
        ]

    @staticmethod
    def filter_tools_for_context(
            tools: List[Any],
            *,
            mode: AgentMode,
            source: Optional[ChannelSource] = None,
    ) -> List[Any]:
        return [
            tool for tool in tools
            if ToolResolver._resolve_tool_access(tool).allows(mode=mode, source=source)
        ]

    @staticmethod
    def filter_tools_for_mode(
            tools: List[Any],
            *,
            mode: AgentMode,
            source: Optional[ChannelSource] = None,
    ) -> List[Any]:
        return ToolResolver.filter_tools_for_context(
            tools,
            mode=mode,
            source=source,
        )

    @staticmethod
    async def list_available_tools(
            *,
            session_id: str,
            mode: AgentMode,
            source: Optional[ChannelSource] = None,
    ) -> List[Any]:
        filtered = ToolResolver.filter_tools_for_mode(
            await MCPServerManager.get_tools(session_id=session_id),
            mode=mode,
            source=source,
        )
        return ToolResolver._stable_tool_order(filtered)

    @staticmethod
    def selection_description(tool: Any) -> str:
        raw = str(getattr(tool, "description", "") or "").strip()
        if not raw:
            return ""
        first_block = raw.split("\n\n", 1)[0]
        normalized = re.sub(r"\s+", " ", first_block).strip()
        if len(normalized) <= ToolResolver._SELECTION_DESC_MAX_LEN:
            return normalized
        return normalized[: ToolResolver._SELECTION_DESC_MAX_LEN - 3].rstrip() + "..."

    @staticmethod
    def _resolve_tool_access(tool: Any) -> ToolAccess:
        declared = getattr(tool, "tool_access", None)
        if isinstance(declared, ToolAccess):
            return declared
        configured = MCPServerManager.get_configured_tool_access(getattr(tool, "name", ""))
        if isinstance(configured, ToolAccess):
            return configured
        return Constants.ToolAccessRegistry.resolve(getattr(tool, "name", ""))

    @staticmethod
    def get_provider_family(provider_id: str) -> Optional[str]:
        """返回 provider family，查找失败返回 None。"""
        try:
            return model_card_manager.get_active_provider(provider_id).family
        except KeyError:
            return None

    @staticmethod
    def supports_feature(provider_id: str, model_id: str, feature: str) -> bool:
        """判断指定 provider/model 是否支持某个 feature。

        按 provider family match case 分支，anthropic / openai 细查 model features，
        其余 family 一律返回 False。查找异常静默降级。
        """
        try:
            provider = model_card_manager.get_active_provider(provider_id)
            match provider.family:
                case "anthropic" | "openai":
                    return model_card_manager.find_model(model_id, provider_id).supports(feature)
                case _:
                    return False
        except KeyError:
            return False

    @staticmethod
    def deferred_tool_transport(
            provider_id: str,
            model_id: str,
    ) -> DeferredToolTransport:
        try:
            provider = model_card_manager.get_active_provider(provider_id)
            model_card = model_card_manager.find_model(model_id, provider_id)
        except KeyError:
            return "none"

        return DeferredToolSearchCodec.transport_for_model(
            provider_family=provider.family,
            model_mode=model_card.get_mode(),
            model_id=model_card.id,
            supports_defer=model_card.supports("defer_loading"),
        )

    @staticmethod
    def build_tool_schema(
            tool: Any,
            *,
            description: str,
            parameters: Any,
            agent_tool_description: str,
            supports_defer: bool,
            lazy_names: set[str],
    ) -> Dict[str, Any]:
        """构建单个工具的 litellm schema，按需注入 defer_loading。"""
        schema: Dict[str, Any] = {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": description or (
                    agent_tool_description
                    if tool.name == Constants.ToolNames.AGENT
                    else tool.description
                ),
                "parameters": parameters,
            },
        }
        if (
                supports_defer
                and tool.name in lazy_names
                and tool.name != Constants.ToolNames.TOOL_SEARCH
        ):
            schema["defer_loading"] = True
        return schema

    @staticmethod
    def build_openai_tool_search_schema(
            *,
            description: str,
            parameters: Any,
    ) -> Dict[str, Any]:
        return {
            "type": "tool_search",
            "execution": "client",
            "description": description,
            "parameters": parameters,
        }

    @staticmethod
    def _history_contains_tool_blocks(messages: Optional[List[Any]]) -> bool:
        if not messages:
            return False
        for message in messages:
            for part in getattr(message, "parts", []):
                if isinstance(part, ToolPart):
                    return True
        return False

    @staticmethod
    def _infer_side_request_context(
            messages: Optional[List[Any]],
    ) -> tuple[str, AgentMode, Optional[ChannelSource], Optional[str]]:
        agent_name = "main"
        mode = AgentMode.TUI
        source: Optional[ChannelSource] = None
        user_id: Optional[str] = None

        if not messages:
            return agent_name, mode, source, user_id

        for message in reversed(messages):
            info = getattr(message, "info", None)
            if isinstance(info, UserMessage):
                return info.agent, info.mode, info.source, info.user_id

        for message in reversed(messages):
            info = getattr(message, "info", None)
            if isinstance(info, AssistantMessage):
                agent_name = info.agent
                break

        return agent_name, mode, source, user_id

    @staticmethod
    async def resolve_side_request_tools(
            *,
            session_id: str,
            provider_id: str,
            model_id: str,
            messages: Optional[List[Any]],
    ) -> Optional[List[Dict[str, Any]]]:
        if not ToolResolver._history_contains_tool_blocks(messages):
            return None

        agent_name, mode, source, user_id = ToolResolver._infer_side_request_context(messages)

        class _NoopProcessor:
            @staticmethod
            def part_from_tool_call(_call_id: str):
                return None

        resolved = await ToolResolver.resolve(
            session_id=session_id,
            message_id="side-request",
            abort=asyncio.Event(),
            agent_name=agent_name,
            messages=messages,
            processor=_NoopProcessor(),
            provider_id=provider_id,
            model_id=model_id,
            mode=mode,
            source=source,
            user_id=user_id,
            activation=ToolActivationManager(),
            is_first_step=True,
        )
        return resolved.litellm_tools

    @staticmethod
    async def resolve(
            session_id: str,
            message_id: str,
            abort: asyncio.Event,
            agent_name: str,
            messages: Optional[List[Any]],
            processor: Any,
            provider_id: str,
            model_id: str,
            mode: AgentMode = AgentMode.TUI,
            parent_session_id: Optional[str] = None,
            source: Optional[ChannelSource] = None,
            user_id: Optional[str] = None,
            activation: Optional[ToolActivationManager] = None,
            is_first_step: bool = False,
    ) -> ResolvedTools:
        """Build litellm tool schema list + unified execution function.

        Track 1 (Builtin FunctionTool): context injection → set_context → tool.run()
        Track 2 (External MCP):         context injection → ctx.tool_ask() → tool.run() → content parsing → truncate
        """

        all_tools = ToolResolver.filter_tools_for_mode(
            await MCPServerManager.get_tools(session_id=session_id),
            mode=mode,
            source=source,
        )
        ordered_tools = ToolResolver._stable_tool_order(all_tools)
        tool_map: Dict[str, Any] = {ToolResolver._tool_name(t): t for t in ordered_tools}

        supports_defer = ToolResolver.supports_feature(provider_id, model_id, "defer_loading")
        deferred_transport = ToolResolver.deferred_tool_transport(provider_id, model_id)
        lazy_names = (
            MCPServerManager.get_lazy_tool_names(all_tools, session_id=session_id)
            if supports_defer else set()
        )

        # defer_loading 激活管理：fresh in-memory entry 的首次请求前恢复历史激活记录
        if supports_defer and activation is not None and is_first_step:
            await activation.restore(session_id, messages=messages)

        # 动态构建 Agent tool description
        # NOTE: 延迟 import — 循环依赖 prompt → mcp.builtins.agent → agent_manager → prompt
        agent_tool_description = await build_description(caller_agent=agent_name)
        schema_cache: Dict[str, Dict[str, Any]] = {}

        async def _get_chat_tool_schema(tool_name: str) -> Dict[str, Any]:
            cached = schema_cache.get(tool_name)
            if cached is not None:
                return copy.deepcopy(cached)

            target_tool = tool_map[tool_name]
            base_description = (
                agent_tool_description
                if target_tool.name == Constants.ToolNames.AGENT
                else target_tool.description
            )
            tool_definition = await PluginManager.trigger(
                "tool.definition",
                ToolDefinitionHookInput(toolID=target_tool.name),
                ToolDefinitionHookOutput(
                    description=base_description,
                    parameters=copy.deepcopy(target_tool.parameters),
                ),
            )
            schema = ToolResolver.build_tool_schema(
                target_tool,
                description=tool_definition.description,
                parameters=tool_definition.parameters,
                agent_tool_description=agent_tool_description,
                supports_defer=supports_defer,
                lazy_names=lazy_names,
            )
            schema_cache[tool_name] = copy.deepcopy(schema)
            return copy.deepcopy(schema)

        async def _get_loaded_tool_schemas(tool_names: list[str]) -> list[Dict[str, Any]]:
            loaded: list[Dict[str, Any]] = []
            for deferred_tool_name in tool_names:
                if deferred_tool_name not in tool_map:
                    continue
                loaded.append(await _get_chat_tool_schema(deferred_tool_name))
            return loaded

        # 已激活的 deferred 工具名（仅 supports_defer 时有意义）
        activated_names = (
            activation.get_activated(session_id)
            if supports_defer and activation is not None
            else frozenset()
        )

        litellm_tools: Optional[List[Dict[str, Any]]] = []
        for tool_name in sorted(tool_map, key=str.casefold):
            t = tool_map[tool_name]
            if not (
                    supports_defer and (
                    t.name == Constants.ToolNames.TOOL_SEARCH
                    or t.name not in lazy_names
                    or t.name in activated_names
            )
                    or not supports_defer and t.name != Constants.ToolNames.TOOL_SEARCH
            ):
                continue

            base_description = (
                agent_tool_description
                if t.name == Constants.ToolNames.AGENT
                else t.description
            )
            tool_definition = await PluginManager.trigger(
                "tool.definition",
                ToolDefinitionHookInput(toolID=t.name),
                ToolDefinitionHookOutput(
                    description=base_description,
                    parameters=copy.deepcopy(t.parameters),
                ),
            )
            if deferred_transport == "openai" and t.name == Constants.ToolNames.TOOL_SEARCH:
                litellm_tools.append(
                    ToolResolver.build_openai_tool_search_schema(
                        description=tool_definition.description,
                        parameters=tool_definition.parameters,
                    )
                )
                continue

            schema = ToolResolver.build_tool_schema(
                t,
                description=tool_definition.description,
                parameters=tool_definition.parameters,
                agent_tool_description=agent_tool_description,
                supports_defer=supports_defer,
                lazy_names=lazy_names,
            )
            schema_cache[tool_name] = copy.deepcopy(schema)
            litellm_tools.append(schema)

        litellm_tools = litellm_tools or None

        def _make_metadata_cb(call_id: str, tool_input: dict):
            async def cb(title: Optional[str] = None, metadata: Optional[Any] = None):
                match = processor.part_from_tool_call(call_id)
                if match and isinstance(match.state, ToolStateRunning):
                    updated_state = ToolStateRunning(
                        input=tool_input,
                        title=title,
                        metadata=metadata,
                        time=match.state.time,
                    )
                    match.state = updated_state
                    await Session.update_part(match)

            return cb

        def _make_context(call_id: str, tool_name: str, tool_input: dict) -> ToolContext:
            return ToolContext(
                session_id=session_id,
                message_id=message_id,
                call_id=call_id,
                abort=abort,
                agent=agent_name,
                tool_name=tool_name,
                messages=messages,
                mode=mode,
                source=source,
                user_id=user_id,
                metadata_cb=_make_metadata_cb(call_id, tool_input),
                parent_session_id=parent_session_id,
            )

        async def _finalize_result(call_id: str, result: ToolExecutionResult) -> ToolExecutionResult:
            truncated = await truncate_output(
                result.output or "",
                agent=agent_name,
                session_id=session_id,
                tool_id=call_id,
            )
            result.output = truncated.content
            result.metadata = {
                **(result.metadata or {}),
                "truncated": truncated.truncated,
                **({"output_path": truncated.output_path} if truncated.output_path else {}),
            }
            return result

        async def _execute(call_id: str, tool_name: str, tool_input: dict) -> ToolExecutionResult:
            tool_info = tool_map.get(tool_name)
            if tool_info is None:
                raise ValueError(f"Unknown tool: {tool_name}")

            # ── canUseTool runtime interceptor (1:1 with CC's qc_) ──
            _overlay = MCPServerManager.get_session_overlay(session_id)
            _can_use = getattr(_overlay, "can_use_tool", None) if _overlay else None
            if _can_use is not None:
                decision = await _can_use(tool_name, tool_input)
                if decision.behavior == "deny":
                    deny_msg = decision.message or f"Tool {tool_name} is not allowed in this context"
                    return ToolExecutionResult(
                        output=f"Error: {deny_msg}",
                        title=tool_name,
                        metadata={"denied": True},
                    )
                if decision.updated_input is not None:
                    tool_input = decision.updated_input

            before = await PluginManager.trigger(
                "tool.execute.before",
                ToolExecuteBeforeHookInput(
                    sessionID=session_id,
                    messageID=message_id,
                    callID=call_id,
                    tool=tool_name,
                    agent=agent_name,
                ),
                ToolExecuteBeforeHookOutput(args=copy.deepcopy(tool_input)),
            )
            tool_input = before.args

            match = processor.part_from_tool_call(call_id)
            if match and isinstance(match.state, ToolStateRunning):
                match.state = ToolStateRunning(
                    input=tool_input,
                    title=match.state.title,
                    metadata=match.state.metadata,
                    time=match.state.time,
                )
                await Session.update_part(match)

            ctx = _make_context(call_id, tool_name, tool_input)

            if isinstance(tool_info, FunctionTool):
                # Track 1: Builtin — 注入 ToolContext via set_context
                with set_context(ctx):
                    tool_result = await race_abort(tool_info.run(tool_input), abort)

                output_text, attachments = ToolResolver._extract_text_and_attachments(
                    cast(list[object] | None, tool_result.content),
                    session_id=session_id,
                    message_id=message_id,
                )
                sc = tool_result.structured_content if isinstance(
                    tool_result.structured_content, dict
                ) else None
                tool_references = sc.pop("tool_references", None) if sc else None
                logger.debug(f"tool_execute tool={tool_name} output={output_text!r} tool_references={tool_references}")

                if (
                        tool_name == Constants.ToolNames.TOOL_SEARCH
                        and deferred_transport == "openai"
                        and tool_references
                ):
                    sc = sc or {}
                    sc[DeferredToolSearchCodec.LOADED_TOOLS_METADATA_KEY] = await _get_loaded_tool_schemas(
                        tool_references
                    )
                    sc[DeferredToolSearchCodec.TRANSPORT_METADATA_KEY] = "openai"

                # 运行时激活：ToolSearch 返回 tool_reference 时记录（仅模型支持时）
                if tool_references and supports_defer and activation is not None:
                    activation.activate_many(session_id, tool_references)

                result = ToolExecutionResult(
                    output=output_text,
                    title="",
                    metadata=sc or {},
                    attachments=attachments or None,
                    permission_feedbacks=ctx.tool_drain_permission_feedbacks(),
                    tool_references=tool_references,
                )
                after = await PluginManager.trigger(
                    "tool.execute.after",
                    ToolExecuteAfterHookInput(
                        sessionID=session_id,
                        messageID=message_id,
                        callID=call_id,
                        tool=tool_name,
                        agent=agent_name,
                        args=copy.deepcopy(tool_input),
                    ),
                    ToolExecuteAfterHookOutput(
                        title=result.title,
                        output=result.output,
                        metadata=copy.deepcopy(result.metadata),
                        attachments=copy.deepcopy(result.attachments),
                    ),
                )
                result.title = after.title
                result.output = after.output
                result.metadata = after.metadata
                result.attachments = after.attachments
                return await _finalize_result(call_id, result)
            else:
                # Track 2: 外部 MCP — permission check + content 解析
                permission_name = Constants.ToolPermissionMap.permission_for_tool_name(tool_name)
                await ctx.tool_ask(
                    permission=cast(
                        PermissionName,
                        Constants.ToolPermissionMap.canonical_permission_name(permission_name),
                    )
                )
                tool_result = await race_abort(tool_info.run(tool_input), abort)
                raw_text, attachments = ToolResolver._extract_text_and_attachments(
                    cast(list[object] | None, tool_result.content),
                    session_id=session_id,
                    message_id=message_id,
                )
                meta: dict = {}
                if isinstance(tool_result.structured_content, dict):
                    meta = dict(tool_result.structured_content)

                result = ToolExecutionResult(
                    output=raw_text,
                    title="",
                    metadata=meta,
                    attachments=attachments if attachments else None,
                    permission_feedbacks=ctx.tool_drain_permission_feedbacks(),
                )
                after = await PluginManager.trigger(
                    "tool.execute.after",
                    ToolExecuteAfterHookInput(
                        sessionID=session_id,
                        messageID=message_id,
                        callID=call_id,
                        tool=tool_name,
                        agent=agent_name,
                        args=copy.deepcopy(tool_input),
                    ),
                    ToolExecuteAfterHookOutput(
                        title=result.title,
                        output=result.output,
                        metadata=copy.deepcopy(result.metadata),
                        attachments=copy.deepcopy(result.attachments),
                    ),
                )
                result.title = after.title
                result.output = after.output
                result.metadata = after.metadata
                result.attachments = after.attachments
                return await _finalize_result(call_id, result)

        return ResolvedTools(
            litellm_tools=litellm_tools,
            execute=_execute,
        )

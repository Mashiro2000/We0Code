from __future__ import annotations

from typing import Any

from loguru import logger

from we0_agent.core.plugins.types import (
    ChatHeadersHookInput,
    ChatHeadersHookOutput,
    ChatParamsHookInput,
    ChatParamsHookOutput,
    PluginContext,
    SupportsChatHeadersHook,
    SupportsChatParamsHook,
    SupportsToolExecuteAfterHook,
    SupportsToolExecuteBeforeHook,
    ToolExecuteAfterHookInput,
    ToolExecuteAfterHookOutput,
    ToolExecuteBeforeHookInput,
    ToolExecuteBeforeHookOutput,
)


def _preview(value: Any, *, max_length: int = 120) -> Any:
    if isinstance(value, str):
        if len(value) <= max_length:
            return value
        return value[: max_length - 3] + "..."
    if isinstance(value, dict):
        return {str(key): _preview(val, max_length=max_length) for key, val in value.items()}
    if isinstance(value, list):
        return [_preview(item, max_length=max_length) for item in value]
    return value


class DebugTracePlugin(
    SupportsChatParamsHook,
    SupportsChatHeadersHook,
    SupportsToolExecuteBeforeHook,
    SupportsToolExecuteAfterHook,
):
    def __init__(self, ctx: PluginContext) -> None:
        self._prefix = "[plugin:debug-trace]"
        logger.debug(
            "{} initialized directory={} worktree={}",
            self._prefix,
            ctx.directory,
            ctx.worktree,
        )

    async def chat_params(self, input: ChatParamsHookInput, output: ChatParamsHookOutput) -> None:
        logger.debug(
            "{} chat.params session={} provider={}/{} agent={} temperature={} top_p={} top_k={} options={}",
            self._prefix,
            input.sessionID,
            input.model.providerID,
            input.model.modelID,
            input.agent,
            output.temperature,
            output.topP,
            output.topK,
            _preview(output.options),
        )

    async def chat_headers(self, input: ChatHeadersHookInput, output: ChatHeadersHookOutput) -> None:
        logger.debug(
            "{} chat.headers session={} provider={}/{} agent={} header_keys={}",
            self._prefix,
            input.sessionID,
            input.model.providerID,
            input.model.modelID,
            input.agent,
            sorted(output.headers.keys()),
        )

    async def tool_execute_before(
            self,
            input: ToolExecuteBeforeHookInput,
            output: ToolExecuteBeforeHookOutput,
    ) -> None:
        logger.debug(
            "{} tool.execute.before session={} message={} call={} tool={} args={}",
            self._prefix,
            input.sessionID,
            input.messageID,
            input.callID,
            input.tool,
            _preview(output.args),
        )

    async def tool_execute_after(
            self,
            input: ToolExecuteAfterHookInput,
            output: ToolExecuteAfterHookOutput,
    ) -> None:
        logger.debug(
            "{} tool.execute.after session={} message={} call={} tool={} title={} output={} metadata_keys={} attachments={}",
            self._prefix,
            input.sessionID,
            input.messageID,
            input.callID,
            input.tool,
            output.title,
            _preview(output.output),
            sorted(output.metadata.keys()),
            len(output.attachments or []),
        )

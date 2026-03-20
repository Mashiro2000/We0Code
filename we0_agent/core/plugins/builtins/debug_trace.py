from __future__ import annotations

from typing import Any

from loguru import logger

from we0_agent.core.plugins.types import (
    LLMHeadersHookInput,
    LLMHeadersHookOutput,
    LLMParamsHookInput,
    LLMParamsHookOutput,
    LLMResponseHookInput,
    LLMResponseHookOutput,
    PluginContext,
    SupportsLLMHeadersHook,
    SupportsLLMParamsHook,
    SupportsLLMResponseHook,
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


def _normalize_image_format(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    if not normalized:
        return None
    if normalized == "jpg":
        return "jpeg"
    return normalized


def _image_block_summaries(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    for message_index, message in enumerate(messages):
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for content_index, block in enumerate(content):
            if not isinstance(block, dict):
                continue
            block_map: dict[str, object] = {
                key: value for key, value in block.items() if isinstance(key, str)
            }
            if block_map.get("type") != "image_url":
                continue
            image_url = block_map.get("image_url")
            image_map = (
                {key: value for key, value in image_url.items() if isinstance(key, str)}
                if isinstance(image_url, dict)
                else None
            )
            url = image_map.get("url") if image_map is not None else None
            format_hint = _normalize_image_format(image_map.get("format")) if image_map is not None else None
            url_kind: str | None = None
            url_header: str | None = None
            media_type: str | None = None
            if isinstance(url, str):
                if url.startswith("data:"):
                    url_kind = "data"
                    url_header = url.split(",", 1)[0]
                    media_type = url_header[5:].split(";", 1)[0].strip().lower() or None
                else:
                    url_kind = "remote"
            else:
                url_kind = type(url).__name__

            expected_format = None
            if isinstance(media_type, str) and media_type.startswith("image/"):
                expected_format = media_type.split("/", 1)[1]
            summaries.append({
                "message_index": message_index,
                "role": message.get("role"),
                "content_index": content_index,
                "format_hint": format_hint,
                "url_kind": url_kind,
                "url_media_type": media_type,
                "url_header": _preview(url_header, max_length=80),
                "format_mismatch": bool(format_hint and expected_format and format_hint != expected_format),
            })
    return summaries


class DebugTracePlugin(
    SupportsLLMParamsHook,
    SupportsLLMHeadersHook,
    SupportsLLMResponseHook,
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

    async def llm_params(self, input: LLMParamsHookInput, output: LLMParamsHookOutput) -> None:
        logger.debug(
            "{} llm.params session={} provider={}/{} agent={} temperature={} top_p={} max_tokens={} tools={} tool_choice={} reasoning_effort={} verbosity={} thinking={} extra_body={}",
            self._prefix,
            input.session_id,
            input.provider_id,
            input.model_id,
            input.agent,
            output.temperature,
            output.top_p,
            output.max_tokens,
            len(output.tools or []),
            output.tool_choice,
            output.reasoning_effort,
            output.verbosity,
            output.thinking,
            _preview(output.extra_body),
        )
        image_blocks = _image_block_summaries(input.messages)
        if image_blocks:
            logger.debug(
                "{} llm.params.images session={} provider={}/{} agent={} count={} images={}",
                self._prefix,
                input.session_id,
                input.provider_id,
                input.model_id,
                input.agent,
                len(image_blocks),
                _preview(image_blocks, max_length=240),
            )

    async def llm_headers(self, input: LLMHeadersHookInput, output: LLMHeadersHookOutput) -> None:
        logger.debug(
            "{} llm.headers session={} provider={}/{} agent={} header_keys={}",
            self._prefix,
            input.session_id,
            input.provider_id,
            input.model_id,
            input.agent,
            sorted(output.headers.keys()),
        )

    async def llm_response(self, input: LLMResponseHookInput, output: LLMResponseHookOutput) -> None:
        logger.debug(
            "{} llm.response session={} message={} provider={}/{} agent={} finish={} error={} tokens(total={} input={} output={} reasoning={} cache_read={} cache_write={}) cost={}",
            self._prefix,
            input.session_id,
            input.message_id,
            input.provider_id,
            input.model_id,
            input.agent,
            input.finish_reason,
            type(input.error).__name__ if input.error is not None else None,
            output.total_tokens,
            output.input_tokens,
            output.output_tokens,
            output.reasoning_tokens,
            output.cache_read_tokens,
            output.cache_write_tokens,
            output.cost,
        )

    async def tool_execute_before(
            self,
            input: ToolExecuteBeforeHookInput,
            output: ToolExecuteBeforeHookOutput,
    ) -> None:
        logger.debug(
            "{} tool.execute.before session={} message={} call={} tool={} args={}",
            self._prefix,
            input.session_id,
            input.message_id,
            input.call_id,
            input.tool_name,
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
            input.session_id,
            input.message_id,
            input.call_id,
            input.tool_name,
            output.title,
            _preview(output.output),
            sorted(output.metadata.keys()),
            len(output.attachments or []),
        )

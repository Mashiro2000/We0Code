from __future__ import annotations

import copy
from typing import Any, Literal, Mapping, Sequence

from we0_agent.common.constants.constants import Constants

DeferredToolTransport = Literal["none", "anthropic", "openai"]


class DeferredToolSearchCodec:
    TOOL_CALL_MARKER_KEY = "_we0_tool_search"
    OUTPUT_BLOCK_TYPE = "we0_tool_search_output"
    LOADED_TOOLS_METADATA_KEY = "loaded_tools"
    TRANSPORT_METADATA_KEY = "deferred_tool_transport"

    @staticmethod
    def transport_for_model(
        *,
        provider_family: str | None,
        model_mode: str | None,
        model_id: str,
        supports_defer: bool,
    ) -> DeferredToolTransport:
        if not supports_defer:
            return "none"

        family = (provider_family or "").strip().lower()
        if family == "anthropic":
            return "anthropic"
        if family != "openai":
            return "none"

        normalized_model_id = (model_id or "").strip().lstrip("/").lower()
        if model_mode == "responses" or normalized_model_id.startswith("responses/"):
            return "openai"
        return "none"

    @staticmethod
    def build_tool_call_marker(*, execution: str = "client") -> dict[str, str]:
        return {"execution": execution}

    @staticmethod
    def mark_tool_call(
        tool_call: Mapping[str, Any],
        *,
        execution: str = "client",
    ) -> dict[str, Any]:
        marked = dict(tool_call)
        marked[DeferredToolSearchCodec.TOOL_CALL_MARKER_KEY] = (
            DeferredToolSearchCodec.build_tool_call_marker(execution=execution)
        )
        return marked

    @staticmethod
    def get_tool_call_marker(tool_call: Mapping[str, Any] | None) -> dict[str, Any] | None:
        if not isinstance(tool_call, Mapping):
            return None
        marker = tool_call.get(DeferredToolSearchCodec.TOOL_CALL_MARKER_KEY)
        return dict(marker) if isinstance(marker, Mapping) else None

    @staticmethod
    def strip_tool_call_marker(tool_call: Mapping[str, Any]) -> dict[str, Any]:
        cleaned = dict(tool_call)
        cleaned.pop(DeferredToolSearchCodec.TOOL_CALL_MARKER_KEY, None)
        return cleaned

    @staticmethod
    def build_output_block(
        *,
        tools: Sequence[Mapping[str, Any]],
        execution: str = "client",
        status: str = "completed",
    ) -> dict[str, Any]:
        return {
            "type": DeferredToolSearchCodec.OUTPUT_BLOCK_TYPE,
            "execution": execution,
            "status": status,
            "tools": [copy.deepcopy(dict(tool)) for tool in tools],
        }

    @staticmethod
    def build_provider_tool_result_content(
        *,
        transport: DeferredToolTransport,
        references: Sequence[str] | None,
        output_text: str | None,
        loaded_tools: Sequence[Mapping[str, Any]] | None = None,
    ) -> Any:
        normalized_refs = [
            name.strip()
            for name in (references or [])
            if isinstance(name, str) and name.strip()
        ]

        if transport == "anthropic":
            # notes: Anthropic deferred-tool results stay pure tool_reference blocks.
            return [
                {"type": "tool_reference", "tool_name": name}
                for name in normalized_refs
            ]

        if transport == "openai":
            normalized_loaded_tools = [
                copy.deepcopy(dict(tool))
                for tool in (loaded_tools or [])
                if isinstance(tool, Mapping)
            ]
            if normalized_loaded_tools:
                content: list[dict[str, Any]] = [
                    DeferredToolSearchCodec.build_output_block(
                        tools=normalized_loaded_tools,
                    )
                ]
                if output_text:
                    content.append({"type": "text", "text": output_text})
                return content

        return output_text

    @staticmethod
    def find_output_block(content: Any) -> dict[str, Any] | None:
        if not isinstance(content, list):
            return None
        for block in content:
            if not isinstance(block, Mapping):
                continue
            if block.get("type") != DeferredToolSearchCodec.OUTPUT_BLOCK_TYPE:
                continue
            return dict(block)
        return None

    @staticmethod
    def strip_output_block(content: Any) -> list[Any]:
        if not isinstance(content, list):
            return []
        return [
            copy.deepcopy(block)
            for block in content
            if not (
                isinstance(block, Mapping)
                and block.get("type") == DeferredToolSearchCodec.OUTPUT_BLOCK_TYPE
            )
        ]

    @staticmethod
    def loaded_tools_from_metadata(
        metadata: Mapping[str, Any] | None,
    ) -> list[dict[str, Any]] | None:
        if not isinstance(metadata, Mapping):
            return None
        loaded_tools = metadata.get(DeferredToolSearchCodec.LOADED_TOOLS_METADATA_KEY)
        if not isinstance(loaded_tools, list):
            return None

        normalized: list[dict[str, Any]] = []
        for tool in loaded_tools:
            if isinstance(tool, Mapping):
                normalized.append(copy.deepcopy(dict(tool)))
        return normalized or None

    @staticmethod
    def metadata_transport(metadata: Mapping[str, Any] | None) -> DeferredToolTransport:
        if not isinstance(metadata, Mapping):
            return "none"
        transport = metadata.get(DeferredToolSearchCodec.TRANSPORT_METADATA_KEY)
        if transport in {"anthropic", "openai"}:
            return transport
        return "none"

    @staticmethod
    def tool_names_from_loaded_tools(tools: Sequence[Mapping[str, Any]]) -> list[str]:
        names: list[str] = []
        for tool in tools:
            name = DeferredToolSearchCodec._tool_name(tool)
            if name:
                names.append(name)
        return names

    @staticmethod
    def build_activated_summary(
        *,
        references: Sequence[str] | None = None,
        loaded_tools: Sequence[Mapping[str, Any]] | None = None,
    ) -> str:
        names = [
            name.strip()
            for name in (references or [])
            if isinstance(name, str) and name.strip()
        ]
        if not names and loaded_tools:
            names = DeferredToolSearchCodec.tool_names_from_loaded_tools(loaded_tools)
        if not names:
            return ""
        return "Activated deferred tools: " + ", ".join(names)

    @staticmethod
    def is_openai_native_tool_search_result(
        *,
        tool_name: str,
        metadata: Mapping[str, Any] | None,
    ) -> bool:
        return (
            tool_name == Constants.ToolNames.TOOL_SEARCH
            and DeferredToolSearchCodec.metadata_transport(metadata) == "openai"
            and DeferredToolSearchCodec.loaded_tools_from_metadata(metadata) is not None
        )

    @staticmethod
    def _tool_name(tool: Mapping[str, Any]) -> str:
        tool_type = str(tool.get("type") or "").strip()
        if tool_type == "function":
            fn = tool.get("function")
            if isinstance(fn, Mapping):
                name = fn.get("name")
                if isinstance(name, str) and name.strip():
                    return name.strip()
        name = tool.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
        return ""

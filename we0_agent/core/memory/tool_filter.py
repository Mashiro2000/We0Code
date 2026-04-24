"""Runtime tool interceptor for memory fork-agent sessions.

1:1 with Claude Code's ``createAutoMemCanUseTool()``.

The restriction lives in a runtime ``can_use_tool`` callback, not schema
filtering, so the tool schema stays identical to the parent session and
prompt-cache sharing is preserved.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import tree_sitter_bash
from tree_sitter import Language, Node, Parser

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.runtime_context import RuntimeLabel
from we0_agent.core.mcp.models import CanUseToolCallback, CanUseToolResult, SessionToolOverlay
from we0_agent.core.session.runtime_lane import RuntimeLaneRegistry

_READ_ONLY_BASH_COMMANDS = frozenset({
    "awk",
    "basename",
    "cat",
    "cut",
    "date",
    "dirname",
    "echo",
    "env",
    "file",
    "find",
    "grep",
    "head",
    "jq",
    "ls",
    "pwd",
    "readlink",
    "realpath",
    "rg",
    "sed",
    "shasum",
    "sort",
    "stat",
    "tail",
    "tr",
    "uniq",
    "wc",
})

_DENIED_BASH_NODE_TYPES = frozenset({
    "command_substitution",
    "file_redirect",
    "herestring_redirect",
    "heredoc_redirect",
    "process_substitution",
    "redirected_statement",
})


class MemoryToolFilter:
    """Factory for memory-agent runtime tool restrictions."""

    @classmethod
    def create_can_use_tool(cls, memory_dir: str | Path) -> CanUseToolCallback:
        """Return a ``canUseTool`` callback aligned with Claude Code.

        - ``Read`` / ``Grep`` / ``Glob`` are allowed unrestricted
        - ``Bash`` is allowed only for read-only commands
        - ``Edit`` / ``Write`` are allowed only within *memory_dir*
        """
        resolved_dir = os.path.realpath(str(memory_dir))
        deny_msg = (
            f"only {Constants.ToolNames.READ}, {Constants.ToolNames.GREP}, "
            f"{Constants.ToolNames.GLOB}, read-only {Constants.ToolNames.BASH}, "
            f"and {Constants.ToolNames.EDIT}/{Constants.ToolNames.WRITE} within "
            f"{memory_dir} are allowed"
        )

        async def _can_use_tool(tool_name: str, tool_input: dict[str, Any]) -> CanUseToolResult:
            if tool_name in (
                Constants.ToolNames.READ,
                Constants.ToolNames.GREP,
                Constants.ToolNames.GLOB,
            ):
                return CanUseToolResult(behavior="allow", updated_input=tool_input)

            if tool_name == Constants.ToolNames.BASH and cls._bash_is_read_only(tool_input):
                return CanUseToolResult(behavior="allow", updated_input=tool_input)

            if tool_name in (Constants.ToolNames.EDIT, Constants.ToolNames.WRITE):
                file_path = tool_input.get("file_path", "")
                if isinstance(file_path, str) and cls._is_within(file_path, resolved_dir):
                    return CanUseToolResult(behavior="allow", updated_input=tool_input)

            return CanUseToolResult(
                behavior="deny",
                message=deny_msg,
                decision_reason={"type": "other", "reason": deny_msg},
            )

        return _can_use_tool

    @staticmethod
    def build_overlay(memory_dir: str | Path) -> SessionToolOverlay:
        """Create a :class:`SessionToolOverlay` with runtime ``can_use_tool``.

        No ``shadowed_tool_names`` — tool schema stays intact for cache.
        """
        resolved_dir = os.path.realpath(str(memory_dir))
        return SessionToolOverlay(
            trusted_roots={resolved_dir},
            can_use_tool=MemoryToolFilter.create_can_use_tool(memory_dir),
        )

    @staticmethod
    def build_trusted_roots(*roots: str | Path) -> set[str]:
        resolved_roots: set[str] = set()
        for root in roots:
            try:
                resolved_roots.add(os.path.realpath(str(root)))
            except (OSError, ValueError):
                continue
        return resolved_roots

    @classmethod
    def should_bypass_path_permission(
        cls,
        session_id: str,
        file_path: str | Path,
    ) -> bool:
        roots = cls._trusted_roots(session_id)
        if not roots:
            return False
        try:
            normalized = os.path.realpath(str(file_path))
        except (OSError, ValueError):
            return False
        return any(cls._is_within(normalized, root) for root in roots)

    @classmethod
    def should_bypass_bash_permission(
        cls,
        session_id: str,
        *,
        command: str,
        external_paths: list[str],
    ) -> bool:
        roots = cls._trusted_roots(session_id)
        if not roots or not external_paths:
            return False
        if not cls._bash_is_read_only({"command": command}):
            return False
        return all(
            any(cls._is_within(path, root) for root in roots)
            for path in external_paths
        )

    @classmethod
    def should_bypass_search_permission(cls, tool_name: str) -> bool:
        execution = RuntimeLaneRegistry.current()
        if execution.label != RuntimeLabel.DREAM:
            return False
        normalized_tool = (tool_name or "").strip().lower()
        return normalized_tool in {
            Constants.ToolNames.GREP.lower(),
            Constants.ToolNames.GLOB.lower(),
        }

    @classmethod
    def is_path_within_memory_dir(cls, file_path: str, memory_dir: str | Path) -> bool:
        """Return True if *file_path* is inside *memory_dir*."""
        return cls._is_within(file_path, os.path.realpath(str(memory_dir)))

    @classmethod
    def _bash_is_read_only(cls, tool_input: dict[str, Any]) -> bool:
        command = tool_input.get("command", "")
        if not isinstance(command, str) or not command.strip():
            return False

        tree = cls._get_bash_parser().parse(command.encode("utf8"))
        if tree is None or cls._has_denied_bash_nodes(tree.root_node):
            return False

        command_names = cls._extract_command_names(tree.root_node)
        return bool(command_names) and all(name in _READ_ONLY_BASH_COMMANDS for name in command_names)

    @classmethod
    def _extract_command_names(cls, node: Node) -> list[str]:
        names: list[str] = []
        for command_node in cls._descendants_of_type(node, "command"):
            for index in range(command_node.child_count):
                child = command_node.child(index)
                if child is None:
                    continue
                if child.type not in {"command_name", "word"}:
                    continue
                raw_text = child.text
                if raw_text is None:
                    continue
                names.append(Path(raw_text.decode("utf8")).name)
                break
        return names

    @classmethod
    def _has_denied_bash_nodes(cls, node: Node) -> bool:
        if node.type in _DENIED_BASH_NODE_TYPES:
            return True
        for index in range(node.child_count):
            child = node.child(index)
            if child is not None and cls._has_denied_bash_nodes(child):
                return True
        return False

    @staticmethod
    def _descendants_of_type(node: Node, node_type: str) -> list[Node]:
        result: list[Node] = []
        if node.type == node_type:
            result.append(node)
        for index in range(node.child_count):
            child = node.child(index)
            if child is not None:
                result.extend(MemoryToolFilter._descendants_of_type(child, node_type))
        return result

    @staticmethod
    @lru_cache(maxsize=1)
    def _get_bash_parser() -> Parser:
        parser = Parser()
        parser.language = Language(tree_sitter_bash.language())
        return parser

    @staticmethod
    def _trusted_roots(session_id: str) -> tuple[str, ...]:
        from we0_agent.core.mcp.mcp_manager import MCPServerManager

        overlay = MCPServerManager.get_session_overlay(session_id)
        if overlay is None:
            return tuple()
        roots = []
        for root in overlay.trusted_roots:
            try:
                normalized = os.path.realpath(root)
            except (OSError, ValueError):
                continue
            if normalized not in roots:
                roots.append(normalized)
        return tuple(roots)

    @staticmethod
    def _is_within(file_path: str, resolved_dir: str) -> bool:
        """Check if *file_path* resolves to a location inside *resolved_dir*."""
        try:
            resolved = os.path.realpath(file_path)
            return resolved.startswith(resolved_dir + os.sep) or resolved == resolved_dir
        except (OSError, ValueError):
            return False

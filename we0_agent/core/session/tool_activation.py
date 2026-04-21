"""
ToolActivationManager — 会话级延迟工具激活管理器

职责：
  跟踪每个会话中已被 tool_reference 激活过的工具名集合。

两种激活来源：
  1. 恢复时（restore）：从当前仍在上下文里的 ToolPart.state.metadata["tool_references"] 重建
  2. 运行时（activate）：search_tools 返回 tool_reference 时即时追加

使用前提：模型需支持 defer_loading feature。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Sequence

if TYPE_CHECKING:
    from we0_agent.core.session.session import MessageWithParts


class ToolActivationManager:
    """
    管理每个会话已激活的延迟工具集合。

    key   = session_id (str)
    value = 已激活工具名集合 (set[str])
    """

    def __init__(self) -> None:
        self._activated: dict[str, set[str]] = {}

    # ── 激活 ─────────────────────────────────────────────────────────────────

    def activate(self, session_id: str, tool_name: str) -> None:
        """运行时：标记单个工具为已激活。"""
        self._activated.setdefault(session_id, set()).add(tool_name)

    def activate_many(self, session_id: str, tool_names: list[str]) -> None:
        """运行时：批量标记工具为已激活。"""
        self._activated.setdefault(session_id, set()).update(tool_names)

    # ── 从历史消息恢复 ────────────────────────────────────────────────────────

    @staticmethod
    def _collect_names(messages: Sequence["MessageWithParts"]) -> set[str]:
        """从当前会话上下文里提取仍然有效的 tool_reference 工具名。"""
        from we0_agent.core.session.message import (
            AssistantMessage,
            CompactionSummaryMetadata,
            ToolPart,
            ToolStateCompleted,
        )

        names: set[str] = set()
        for mwp in messages:
            if isinstance(mwp.info, AssistantMessage):
                metadata = mwp.info.metadata or {}
                if isinstance(metadata, dict):
                    try:
                        parsed = CompactionSummaryMetadata.model_validate(metadata)
                    except Exception:
                        parsed = None
                    if parsed is not None:
                        for name in parsed.pre_compact_discovered_tools or []:
                            if isinstance(name, str) and name.strip():
                                names.add(name.strip())
            for part in mwp.parts:
                if not isinstance(part, ToolPart):
                    continue
                state = part.state
                if not isinstance(state, ToolStateCompleted):
                    continue
                # 已 compact 的 tool result 不会再把 tool_reference 发给模型，不应继续激活。
                if state.time.compacted is not None:
                    continue
                refs = (state.metadata or {}).get("tool_references")
                if not isinstance(refs, list):
                    continue
                for name in refs:
                    if isinstance(name, str):
                        names.add(name)
        return names

    async def restore(
            self,
            session_id: str,
            messages: Sequence["MessageWithParts"] | None = None,
    ) -> None:
        """
        恢复时：从当前仍会发给模型的消息上下文中，提取已激活的 deferred 工具名。

        持久化格式不是 provider 原始 tool_result block，而是 ToolPart.state.metadata:
          {"tool_references": ["get_weather"]}
        """
        from we0_agent.core.session.session import Session
        from we0_agent.core.session.helper.loop_helper import (
            CompactionModelHistoryBuilder,
            filter_compacted,
        )

        session_history = list(messages) if messages is not None else await Session.stream_messages(session_id)
        history = CompactionModelHistoryBuilder.build(
            current_messages=filter_compacted(session_history),
            session_messages=session_history,
        )
        names = self._collect_names(history)
        if names:
            self._activated[session_id] = set(names)
            return
        self._activated.pop(session_id, None)

    # ── 查询 ─────────────────────────────────────────────────────────────────

    def get_activated(self, session_id: str) -> frozenset[str]:
        """返回该会话已激活的工具名集合（空集合表示尚无激活）。"""
        return frozenset(self._activated.get(session_id, set()))

    def is_activated(self, session_id: str, tool_name: str) -> bool:
        """判断某个工具在该会话中是否已激活。"""
        return tool_name in self._activated.get(session_id, set())

    # ── 清理 ─────────────────────────────────────────────────────────────────

    def clear(self, session_id: str) -> None:
        """清除某个会话的激活记录（会话结束时调用）。"""
        self._activated.pop(session_id, None)

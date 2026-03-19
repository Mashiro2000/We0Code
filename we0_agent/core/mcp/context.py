import asyncio
from functools import lru_cache
from typing import Any, Callable, Coroutine, List, Optional

from fastmcp import FastMCP
from fastmcp.server.context import Context

from we0_agent.common.constants.constants import AgentMode, ChannelSource
from we0_agent.common.domain.entities.permission import PermissionName, PermissionToolRef
from we0_agent.core.permission.permission import PermissionNext


@lru_cache(maxsize=1)
def _get_shared_mcp():
    return FastMCP(name="tool-context")


class ToolContext(Context):
    """
    内建工具执行上下文，携带完整的 session_id 等信息。

    用 _tool_ 前缀避免与 fastmcp Context 已有的 session_id property 冲突。
    """

    def __init__(
            self,
            session_id: str,
            message_id: str,
            call_id: Optional[str],
            abort: asyncio.Event,
            agent: str,
            messages: Optional[List[Any]] = None,
            mode: AgentMode = AgentMode.TUI,
            source: Optional[ChannelSource] = None,
            user_id: Optional[str] = None,
            metadata_cb: Optional[Callable[..., Coroutine]] = None,
            parent_session_id: Optional[str] = None,
    ):
        super().__init__(fastmcp=_get_shared_mcp())
        self._tool_session_id = session_id
        self._tool_message_id = message_id
        self._tool_call_id = call_id
        self._tool_abort = abort
        self._tool_agent = agent
        self._tool_messages = messages
        self._tool_mode = mode
        self._tool_source = source
        self._tool_user_id = user_id
        self._tool_metadata_cb = metadata_cb
        self._tool_parent_session_id = parent_session_id
        self._tool_permission_feedbacks: List[str] = []

    @property
    def tool_session_id(self) -> str:
        return self._tool_session_id

    @property
    def tool_message_id(self) -> str:
        return self._tool_message_id

    @property
    def tool_call_id(self) -> Optional[str]:
        return self._tool_call_id

    @property
    def tool_abort(self) -> asyncio.Event:
        return self._tool_abort

    @property
    def tool_agent(self) -> str:
        return self._tool_agent

    @property
    def tool_parent_session_id(self) -> Optional[str]:
        """父 session id，用于后台任务通知上溯。主 session 时为 None。"""
        return self._tool_parent_session_id

    @property
    def tool_messages(self) -> Optional[List[Any]]:
        return self._tool_messages

    @property
    def tool_mode(self) -> AgentMode:
        return self._tool_mode

    @property
    def tool_source(self) -> Optional[ChannelSource]:
        return self._tool_source

    @property
    def tool_user_id(self) -> Optional[str]:
        return self._tool_user_id

    def tool_drain_permission_feedbacks(self) -> List[str]:
        feedbacks = list(self._tool_permission_feedbacks)
        self._tool_permission_feedbacks.clear()
        return feedbacks

    async def tool_metadata(self, title: Optional[str] = None, metadata: Optional[Any] = None):
        """工具 mid-execution 更新 ToolPart title/metadata"""
        if self._tool_metadata_cb:
            await self._tool_metadata_cb(title=title, metadata=metadata)

    async def tool_ask(
            self,
            permission: PermissionName,
            patterns: Optional[List[str]] = None,
            always: Optional[List[str]] = None,
            metadata: Optional[dict] = None,
            message: Optional[str] = None,
    ) -> Optional[str]:
        """调用 PermissionNext.ask()"""
        tool_ref = None
        if self._tool_call_id:
            tool_ref = PermissionToolRef(
                message_id=self._tool_message_id,
                call_id=self._tool_call_id,
            )

        feedback = await PermissionNext.ask(
            session_id=self._tool_session_id,
            permission=permission,
            patterns=patterns or ["*"],
            always=always or ["*"],
            metadata=metadata or {},
            message=message,
            tool=tool_ref,
        )
        if feedback and feedback.strip():
            self._tool_permission_feedbacks.append(feedback.strip())
        return feedback

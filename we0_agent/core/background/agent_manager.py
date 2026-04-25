"""
后台 Agent 管理器
负责创建、追踪和管理后台运行的 sub-agent 任务。

与 ShellManager 对称：
- ShellManager  管理后台 Bash 进程 (进程级)
- AgentManager  管理后台 Agent 会话 (session 级)
"""
import asyncio
import time
import inspect
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Literal, Optional, Self

from loguru import logger
from pydantic import BaseModel, Field, PrivateAttr, ConfigDict

from we0_agent.common.constants.constants import Constants
from we0_agent.core.background.agent_output import AgentOutputWriter
from we0_agent.core.session.message import TextPart


# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------

class AgentProgress(BaseModel):
    """Agent 执行进度追踪"""
    tool_use_count: int = 0
    token_count: int = 0


class BackgroundAgentInfo(BaseModel):
    """后台 Agent 任务信息 (用于对外暴露，不含内部 asyncio 对象)"""
    id: str
    session_id: str
    parent_session_id: str
    agent_type: str
    description: str
    output_file: str = ""
    status: Literal["running", "completed", "failed", "cancelled"] = "running"
    start_time: float = Field(default_factory=time.time)
    end_time: Optional[float] = None
    result: Optional[str] = None
    error: Optional[str] = None
    progress: AgentProgress = Field(default_factory=AgentProgress)
    visible_in_task_panel: bool = True
    persistent: bool = False
    team_name: Optional[str] = None
    teammate_name: Optional[str] = None


class BackgroundAgent(BaseModel):
    """后台 Agent 任务 (内部完整对象)"""
    model_config = ConfigDict(arbitrary_types_allowed=True)

    id: str
    session_id: str
    parent_session_id: str
    agent_type: str
    description: str
    output_file: str = ""
    status: Literal["running", "completed", "failed", "cancelled"] = "running"
    start_time: float = Field(default_factory=time.time)
    end_time: Optional[float] = None
    result: Optional[str] = None
    error: Optional[str] = None
    progress: AgentProgress = Field(default_factory=AgentProgress)
    visible_in_task_panel: bool = True
    persistent: bool = False
    team_name: Optional[str] = None
    teammate_name: Optional[str] = None

    # 内部: asyncio.Task 引用，不序列化
    _task: Optional[asyncio.Task] = PrivateAttr(default=None)
    # 内部: 完成后的回调
    _on_complete: Optional[Callable[[Self], Awaitable[None]]] = PrivateAttr(default=None)
    _uses_semaphore: bool = PrivateAttr(default=False)

    def get_task(self) -> Optional[asyncio.Task]:
        return self._task

    def set_task(self, task: asyncio.Task) -> None:
        self._task = task

    def get_on_complete(self) -> Optional[Callable[[Self], Awaitable[None]]]:
        return self._on_complete

    def set_on_complete(self, cb: Callable[[Self], Awaitable[None]]) -> None:
        self._on_complete = cb

    def uses_semaphore(self) -> bool:
        return self._uses_semaphore

    def set_uses_semaphore(self, value: bool) -> None:
        self._uses_semaphore = value

    def get_duration(self) -> float:
        end = self.end_time or time.time()
        return end - self.start_time

    def is_running(self) -> bool:
        return self.status == "running"

    def to_info(self) -> BackgroundAgentInfo:
        """转为对外信息对象"""
        return BackgroundAgentInfo(
            id=self.id,
            session_id=self.session_id,
            parent_session_id=self.parent_session_id,
            agent_type=self.agent_type,
            description=self.description,
            output_file=self.output_file,
            status=self.status,
            start_time=self.start_time,
            end_time=self.end_time,
            result=self.result,
            error=self.error,
            progress=self.progress,
            visible_in_task_panel=self.visible_in_task_panel,
            persistent=self.persistent,
            team_name=self.team_name,
            teammate_name=self.teammate_name,
        )


# ---------------------------------------------------------------------------
# 创建结果
# ---------------------------------------------------------------------------

class CreateAgentResult(BaseModel):
    success: bool
    agent_id: Optional[str] = None
    session_id: Optional[str] = None
    error: Optional[str] = None


class AgentStats(BaseModel):
    total: int
    running: int
    completed: int
    failed: int
    cancelled: int
    max_agents: int
    available: int


# ---------------------------------------------------------------------------
# BackgroundAgentManager
# ---------------------------------------------------------------------------

def _close_coroutine(coro: Any) -> None:
    """Safely close an unawaited coroutine to suppress RuntimeWarning."""
    if inspect.iscoroutine(coro):
        coro.close()


class BackgroundAgentManager:
    """
    后台 Agent 管理器 — 与 ShellManager 对称的 session 级后台任务管理。

    核心职责:
    1. 注册后台 agent (register) — 记录 agent 元数据
    2. 启动后台执行 (start) — 把 coroutine 包装为 asyncio.Task
    3. 完成通知 (on_complete callback) — agent 跑完后回调通知父 session
    4. 查询/取消/清理
    """

    def __init__(self, max_agents: int = 10):
        self.max_agents = max_agents
        self._agents: Dict[str, BackgroundAgent] = {}
        self._semaphore = asyncio.Semaphore(max_agents)
        self.output_dir = Path(Constants.PathConstants.opt_put_path) / "agents"
        self.output_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # 注册 + 启动
    # ------------------------------------------------------------------

    def register(
            self,
            agent_id: str,
            session_id: str,
            parent_session_id: str,
            agent_type: str,
            description: str,
            on_complete: Optional[Callable[[BackgroundAgent], Awaitable[None]]] = None,
            *,
            visible_in_task_panel: bool = True,
            persistent: bool = False,
            team_name: Optional[str] = None,
            teammate_name: Optional[str] = None,
    ) -> BackgroundAgent:
        """
        注册一个后台 agent (还未执行)。
        返回 BackgroundAgent 对象，调用方随后调用 start() 启动执行。
        """
        output_file = str(self.output_dir / f"{agent_id}.output")
        agent = BackgroundAgent(
            id=agent_id,
            session_id=session_id,
            parent_session_id=parent_session_id,
            agent_type=agent_type,
            description=description,
            output_file=output_file,
            visible_in_task_panel=visible_in_task_panel,
            persistent=persistent,
            team_name=team_name,
            teammate_name=teammate_name,
        )
        if on_complete is not None:
            agent.set_on_complete(on_complete)
        self._agents[agent_id] = agent
        logger.info(f"[AgentManager] registered background agent {agent_id} type={agent_type}")
        return agent

    async def start(
            self,
            agent_id: str,
            coro: Awaitable[Any],
            *,
            enforce_limit: bool = True,
    ) -> CreateAgentResult:
        """
        启动后台 agent 执行。

        coro: 一个 awaitable，通常是 SessionPrompt.prompt(prompt_input)
        内部包装为 asyncio.Task，在完成/失败时自动更新状态。
        """
        agent = self._agents.get(agent_id)
        if not agent:
            _close_coroutine(coro)
            return CreateAgentResult(success=False, error=f"Agent {agent_id} not registered")

        if enforce_limit and self._semaphore.locked():
            running = sum(1 for a in self._agents.values() if a.is_running())
            agent.status = "failed"
            agent.error = f"Maximum concurrent agents reached ({running}/{self.max_agents})"
            agent.end_time = time.time()
            _close_coroutine(coro)
            return CreateAgentResult(
                success=False,
                error=agent.error,
            )

        if enforce_limit:
            await self._semaphore.acquire()
            agent.set_uses_semaphore(True)
        else:
            agent.set_uses_semaphore(False)

        def _update_progress(tool_use_count: int, token_count: int) -> None:
            agent.progress.tool_use_count = tool_use_count
            agent.progress.token_count = token_count

        writer = AgentOutputWriter(
            agent.session_id,
            agent.output_file,
            on_progress=_update_progress,
        )
        writer.start()

        task = asyncio.create_task(self._run_agent(agent, coro, writer))
        agent.set_task(task)

        return CreateAgentResult(
            success=True,
            agent_id=agent_id,
            session_id=agent.session_id,
        )

    async def _run_agent(self, agent: BackgroundAgent, coro: Any, writer=None) -> None:
        """执行 agent coroutine，完成后更新状态并触发回调"""
        try:
            result = await coro

            # 提取结果文本
            text = ""
            if result and hasattr(result, "parts") and result.parts:

                for p in reversed(result.parts):
                    if isinstance(p, TextPart) and p.text:
                        text = p.text
                        break

            agent.status = "completed"
            agent.result = text
            agent.end_time = time.time()

            # 从 writer 同步 progress
            if writer is not None:
                agent.progress.tool_use_count = writer.tool_use_count
                agent.progress.token_count = writer.total_tokens
            logger.info(
                f"[AgentManager] agent {agent.id} completed "
                f"duration={agent.get_duration():.1f}s"
            )

        except asyncio.CancelledError:
            agent.status = "cancelled"
            agent.end_time = time.time()
            logger.info(f"[AgentManager] agent {agent.id} cancelled")

        except Exception as e:
            agent.status = "failed"
            agent.error = str(e)
            agent.end_time = time.time()
            logger.error(f"[AgentManager] agent {agent.id} failed: {e}")

        finally:
            # flush + stop output writer
            if writer is not None:
                writer.stop()
                await writer.flush()

            if agent.uses_semaphore():
                self._semaphore.release()

            # 触发完成回调 (通知机制的 hook 点)
            on_complete = agent.get_on_complete()
            if on_complete is not None:
                try:
                    await on_complete(agent)
                except Exception as cb_err:
                    logger.error(f"[AgentManager] on_complete callback error: {cb_err}")

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------

    def get(self, agent_id: str) -> Optional[BackgroundAgent]:
        return self._agents.get(agent_id)

    def get_by_session(self, session_id: str) -> Optional[BackgroundAgent]:
        """通过子 session_id 查找 agent"""
        for agent in self._agents.values():
            if agent.session_id == session_id:
                return agent
        return None

    def list_agents(self, *, include_hidden: bool = False) -> List[BackgroundAgentInfo]:
        return [
            a.to_info()
            for a in self._agents.values()
            if include_hidden or a.visible_in_task_panel
        ]

    def list_by_parent(
            self,
            parent_session_id: str,
            *,
            include_hidden: bool = False,
    ) -> List[BackgroundAgentInfo]:
        """列出某个父 session 的所有后台 agent"""
        return [
            a.to_info() for a in self._agents.values()
            if a.parent_session_id == parent_session_id
            and (include_hidden or a.visible_in_task_panel)
        ]

    # ------------------------------------------------------------------
    # 取消 / 清理
    # ------------------------------------------------------------------

    async def cancel(self, agent_id: str) -> bool:
        """取消一个后台 agent"""
        agent = self._agents.get(agent_id)
        if not agent or not agent.is_running():
            return False

        task = agent.get_task()
        if task and not task.done():
            task.cancel()

        # 同时取消子 session 的 prompt loop
        from we0_agent.core.session.prompt import SessionPrompt
        SessionPrompt.cancel(agent.session_id)

        return True

    def remove(self, agent_id: str) -> bool:
        """从内存中移除 agent 记录。"""
        agent = self._agents.get(agent_id)
        if agent is None:
            return False
        if agent.is_running():
            return False
        del self._agents[agent_id]
        return True

    def cleanup_finished(self) -> int:
        """清理已完成的 agent (从内存中移除)"""
        to_remove = [
            aid for aid, agent in self._agents.items()
            if not agent.is_running()
        ]
        for aid in to_remove:
            del self._agents[aid]

        if to_remove:
            logger.debug(f"[AgentManager] cleaned up {len(to_remove)} finished agents")
        return len(to_remove)

    def get_stats(self) -> AgentStats:
        counts: Dict[str, int] = {"running": 0, "completed": 0, "failed": 0, "cancelled": 0}
        for agent in self._agents.values():
            if agent.status in counts:
                counts[agent.status] += 1

        return AgentStats(
            total=len(self._agents),
            running=counts["running"],
            completed=counts["completed"],
            failed=counts["failed"],
            cancelled=counts["cancelled"],
            max_agents=self.max_agents,
            available=self.max_agents - counts["running"],
        )


# ---------------------------------------------------------------------------
# 全局单例
# ---------------------------------------------------------------------------

agent_manager = BackgroundAgentManager()


def get_agent_manager() -> BackgroundAgentManager:
    return agent_manager

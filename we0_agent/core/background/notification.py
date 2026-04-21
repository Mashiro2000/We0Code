"""
后台任务通知管理器

两条路由：

- parent session busy（loop 正在运行）：
    push() 入队 → prompt loop 下次 inject_system_reminders() 时 drain()
    并拼入当前 tool result 的 system-reminder 中，LLM 在下次调用时看到。

- parent session idle（loop 已退出）：
    直接向父 session 写入一条新 UserMessage（含 <task-notification>），
    然后调用 SessionPrompt.loop(resume_existing=True) 主动唤醒 main agent。
"""
from typing import Literal, Optional

from loguru import logger
from pydantic import BaseModel

from we0_agent.core.agent.agent import Agent as _Agent
from we0_agent.core.background.session_dispatcher import BaseSessionDispatcher
from we0_agent.core.background.task_notification_codec import TaskNotificationCodec
# NOTE: SessionPrompt/LoopInput 延迟 import — 循环依赖 notification → prompt → notification
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.message import TextPart, TimeCreated, UserMessage, MessageModel
from we0_agent.core.session.processor import ascending_id, _now
from we0_agent.core.session.session import Session


# ---------------------------------------------------------------------------
# 通知模型
# ---------------------------------------------------------------------------

class TaskNotification(BaseModel):
    """后台任务完成通知"""
    task_id: str
    task_type: Literal["background_agent", "background_shell"]
    agent_type: Optional[str] = None
    description: str
    status: Literal["completed", "failed", "cancelled"]
    result: Optional[str] = None
    error: Optional[str] = None
    duration_ms: Optional[int] = None

    def to_system_reminder(self) -> str:
        """生成注入到 prompt loop 的 <system-reminder> 文本"""
        summary = TaskNotificationCodec.build_summary(
            description=self.description,
            status=self.status,
        )
        lines = [
            "<system-reminder>",
            "A background task completed:",
            "<task-notification>",
            f"<task-id>{self.task_id}</task-id>",
            f"<task-type>{self.task_type}</task-type>",
        ]
        if self.agent_type:
            lines.append(f"<agent-type>{self.agent_type}</agent-type>")
        lines.append(f"<description>{self.description}</description>")
        lines.append(f"<summary>{summary}</summary>")
        lines.append(f"<status>{self.status}</status>")

        if self.result:
            lines.extend(["<result>", self.result, "</result>"])
        if self.error:
            lines.extend(["<error>", self.error, "</error>"])
        if self.duration_ms is not None:
            lines.append(f"<duration>{self.duration_ms}ms</duration>")

        lines.extend(["</task-notification>", "</system-reminder>"])
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# NotificationManager
# ---------------------------------------------------------------------------

class NotificationManager(BaseSessionDispatcher[TaskNotification]):
    """
    后台任务通知管理器。

    按 parent_session_id 维护待消费的通知队列。
    agent_manager / shell_manager 的 on_complete 回调调用 push() 推入通知，
    prompt.py loop 每次迭代开头调用 drain() 取走并清空。
    """

    def __init__(self) -> None:
        super().__init__("Notification")

    def push(self, session_id: str, payload: TaskNotification) -> None:
        """推入一条通知（覆盖基类日志，保留更详细字段）"""
        self._pending[session_id].append(payload)
        logger.info(
            f"[Notification] pushed {payload.task_type} "
            f"task_id={payload.task_id} status={payload.status} "
            f"→ parent={session_id}"
        )

    async def dispatch_now(self, session_id: str, payload: TaskNotification) -> None:
        await self.inject_as_user_message(session_id, payload)

    async def push_or_resume(
            self,
            session_id: str,
            payload: TaskNotification,
    ) -> None:
        """Backward-compatible facade for existing call sites."""
        await super().push_or_resume(session_id, payload)

    @staticmethod
    async def inject_as_user_message(
            parent_session_id: str,
            notification: "TaskNotification",
    ) -> None:
        """
        idle 路径：新建一条 UserMessage 写入 DB，然后 resume loop。
        """

        logger.info(
            f"[Notification] session idle, injecting as UserMessage "
            f"task_id={notification.task_id} → parent={parent_session_id}"
        )

        try:
            model = await Session.get_last_model(parent_session_id)
        except Exception:

            model = MessageModel(provider_id=model_card_manager.default_provider,
                                 model_id=model_card_manager.default_model)

        agent_name = await _Agent.default_agent()

        msg_id = ascending_id("message")
        info = UserMessage(
            id=msg_id,
            session_id=parent_session_id,
            time=TimeCreated(created=_now()),
            agent=agent_name,
            model=model,
        )
        part = TextPart(
            id=ascending_id("part"),
            message_id=msg_id,
            session_id=parent_session_id,
            text=notification.to_system_reminder(),
            synthetic=True,
            metadata={
                "source": "notification",
                "task_id": notification.task_id,
                "task_type": notification.task_type,
                "status": notification.status,
            },
        )

        await Session.update_message(info)
        await Session.update_part(part)

        # idle 路径：session 已不在 sessions dict 里，用 start()（resume_existing=False）
        # 重新进入 loop。若极端竞态下 loop 刚好又启动了，start() 返回 None，
        # 会走 callback 等待路径，由已有的 loop 消费这条新 UserMessage。
        # NOTE: 延迟 import — 循环依赖 notification → prompt → notification
        from we0_agent.common.domain.entities.loop_input import LoopInput
        from we0_agent.core.session.prompt import SessionPrompt
        await SessionPrompt.loop(LoopInput(
            session_id=parent_session_id,
            resume_existing=False,
        ))


# ---------------------------------------------------------------------------
# 全局单例
# ---------------------------------------------------------------------------

notification_manager = NotificationManager()

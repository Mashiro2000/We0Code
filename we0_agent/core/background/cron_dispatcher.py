"""
Cron prompt 分发器

两条路由（复用 BaseSessionDispatcher 模式）：

- session busy（loop 正在运行）：
    push() 入队 → prompt loop 下次 inject_system_reminders() 时 drain()
    并拼入 system-reminder，LLM 在下次调用时看到。

- session idle（loop 已退出）：
    直接注入 UserMessage + resume loop。
"""
from __future__ import annotations

from loguru import logger

from we0_agent.core.agent.agent import Agent as _Agent
from we0_agent.core.background.session_dispatcher import BaseSessionDispatcher
from we0_agent.core.session.message import TextPart, TimeCreated, UserMessage, MessageModel
from we0_agent.core.session.processor import ascending_id, _now
from we0_agent.core.session.session import Session


class CronPrompt:
    """Cron fire 产生的 prompt — payload type for dispatcher."""

    def __init__(self, task_id: str, prompt: str, recurring: bool = True) -> None:
        self.task_id = task_id
        self.prompt = prompt
        self.recurring = recurring

    def to_system_reminder(self) -> str:
        """生成 busy 路径注入到 msgs 的 system-reminder 文本"""
        return (
            f"<system-reminder>\n"
            f"A scheduled cron task fired:\n"
            f"<cron-task-id>{self.task_id}</cron-task-id>\n"
            f"<cron-prompt>{self.prompt}</cron-prompt>\n"
            f"</system-reminder>"
        )


class CronDispatcher(BaseSessionDispatcher[CronPrompt]):
    """
    Cron prompt 分发器。

    CronScheduler fire 时调用 push_or_resume()：
    - busy → push 入队，等 prompt loop drain
    - idle → inject_as_user_message + resume loop
    """

    def __init__(self) -> None:
        super().__init__("CronDispatcher")

    async def dispatch_now(self, session_id: str, payload: CronPrompt) -> None:
        await self.inject_as_user_message(session_id, payload)

    @staticmethod
    async def inject_as_user_message(
            session_id: str,
            payload: CronPrompt,
    ) -> None:
        """idle 路径：注入 UserMessage + resume loop"""
        logger.info(
            f"[CronDispatcher] session idle, injecting cron prompt "
            f"task_id={payload.task_id} → session={session_id}"
        )

        try:
            model = await Session.get_last_model(session_id)
        except Exception:
            from we0_agent.core.provider.model_provider import model_card_manager
            model = MessageModel(
                provider_id=model_card_manager.default_provider,
                model_id=model_card_manager.default_model,
            )

        agent_name = await _Agent.default_agent()

        msg_id = ascending_id("message")
        info = UserMessage(
            id=msg_id,
            session_id=session_id,
            time=TimeCreated(created=_now()),
            agent=agent_name,
            model=model,
        )
        part = TextPart(
            id=ascending_id("part"),
            message_id=msg_id,
            session_id=session_id,
            text=payload.prompt,
            synthetic=True,
            metadata={
                "source": "cron",
                "task_id": payload.task_id,
            },
        )

        await Session.update_message(info)
        await Session.update_part(part)

        # 延迟 import 避免循环依赖
        from we0_agent.common.domain.entities.loop_input import LoopInput
        from we0_agent.core.session.prompt import SessionPrompt
        await SessionPrompt.loop(LoopInput(
            session_id=session_id,
            resume_existing=False,
        ))


# ---------------------------------------------------------------------------
# 全局单例
# ---------------------------------------------------------------------------

cron_dispatcher = CronDispatcher()

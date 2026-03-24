import asyncio
import inspect
from typing import Any, Callable, Dict, List, Optional

from loguru import logger
from pydantic import BaseModel, ConfigDict

from we0_agent.common.domain.entities.bus_message import (
    AgentRuntimeClosedPayload,
    AgentRuntimeModeChangedPayload,
    AgentRuntimeSpawnedPayload,
    InstanceDisposedPayload,
    MessagePartDeltaPayload,
    MessagePartRemovedPayload,
    MessagePartUpdatedPayload,
    MessageRemovedPayload,
    MessageUpdatedPayload,
    SessionCompactedPayload,
    SessionDiffPayload,
    SessionErrorPayload,
    SessionIdlePayload,
    SessionInfoPayload,
    SessionStatusPayload,
    TeamMessageReceivedPayload,
    TeamMessageSentPayload,
)
from we0_agent.common.domain.entities.permission import (
    PermissionAskedPayload,
    PermissionRepliedPayload,
)
from we0_agent.common.domain.entities.question import (
    QuestionAskedPayload,
    QuestionRejectedPayload,
    QuestionRepliedPayload,
)
from we0_agent.core.project.instance import Instance


# ---------------------------------------------------------------------------
# BusEventDef — 泛型，绑定 payload 类型
# ---------------------------------------------------------------------------


class BusEventDef[T](BaseModel):
    type: str


class BusMessage[T](BaseModel):
    """事件信封 — 整条链路传递，只在最终出口序列化"""
    type: str
    payload: T


class BusEvents:
    """全局事件注册中心 — 注册 + 查询 + 所有事件定义"""

    # --- Instance ---
    InstanceDisposed: BusEventDef[InstanceDisposedPayload] = BusEventDef(type="server.instance.disposed")

    # --- Session Events ---
    SessionCreated: BusEventDef[SessionInfoPayload] = BusEventDef(type="session.created")
    SessionUpdated: BusEventDef[SessionInfoPayload] = BusEventDef(type="session.updated")
    SessionDeleted: BusEventDef[SessionInfoPayload] = BusEventDef(type="session.deleted")
    SessionDiff: BusEventDef[SessionDiffPayload] = BusEventDef(type="session.diff")
    SessionError: BusEventDef[SessionErrorPayload] = BusEventDef(type="session.error")

    # --- SessionStatus Events ---
    SessionStatus: BusEventDef[SessionStatusPayload] = BusEventDef(type="session.status")
    SessionIdle: BusEventDef[SessionIdlePayload] = BusEventDef(type="session.idle")  # deprecated
    SessionCompacted: BusEventDef[SessionCompactedPayload] = BusEventDef(type="session.compacted")

    # --- Agent Runtime Events ---
    AgentRuntimeSpawned: BusEventDef[AgentRuntimeSpawnedPayload] = BusEventDef(type="agent.runtime.spawned")
    AgentRuntimeClosed: BusEventDef[AgentRuntimeClosedPayload] = BusEventDef(type="agent.runtime.closed")
    AgentRuntimeModeChanged: BusEventDef[AgentRuntimeModeChangedPayload] = BusEventDef(
        type="agent.runtime.mode_changed")

    # --- Team Message Events ---
    TeamMessageSent: BusEventDef[TeamMessageSentPayload] = BusEventDef(type="team.message.sent")
    TeamMessageReceived: BusEventDef[TeamMessageReceivedPayload] = BusEventDef(type="team.message.received")

    # --- Message Events ---
    MessageUpdated: BusEventDef[MessageUpdatedPayload] = BusEventDef(type="message.updated")
    MessageRemoved: BusEventDef[MessageRemovedPayload] = BusEventDef(type="message.removed")
    MessagePartUpdated: BusEventDef[MessagePartUpdatedPayload] = BusEventDef(type="message.part.updated")
    MessagePartDelta: BusEventDef[MessagePartDeltaPayload] = BusEventDef(type="message.part.delta")
    MessagePartRemoved: BusEventDef[MessagePartRemovedPayload] = BusEventDef(type="message.part.removed")

    # --- Question ---
    QuestionAsked: BusEventDef[QuestionAskedPayload] = BusEventDef(type="question.asked")
    QuestionReplied: BusEventDef[QuestionRepliedPayload] = BusEventDef(type="question.replied")
    QuestionRejected: BusEventDef[QuestionRejectedPayload] = BusEventDef(type="question.rejected")

    # --- Permission ---
    PermissionAsked: BusEventDef[PermissionAskedPayload] = BusEventDef(type="permission.asked")
    PermissionReplied: BusEventDef[PermissionRepliedPayload] = BusEventDef(type="permission.replied")

    @classmethod
    def get(cls, _type: str) -> Optional[BusEventDef]:
        """按 type 字符串查询已注册的事件定义"""
        return cls.all().get(_type)

    @classmethod
    def all(cls) -> Dict[str, BusEventDef]:
        """返回所有已注册事件"""
        return {
            v.type: v
            for v in vars(cls).values()
            if isinstance(v, BusEventDef)
        }


# ---------------------------------------------------------------------------
# BusState — per-instance 订阅状态
# ---------------------------------------------------------------------------

Subscription = Callable[[BusMessage], Any]


class BusState(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    subscriptions: Dict[str, List[Subscription]] = {}


async def dispose_bus_state(state: BusState) -> None:
    """触发 InstanceDisposed 给通配符订阅者"""
    wildcard = state.subscriptions.get("*")
    if not wildcard:
        return
    directory = Instance.directory()
    msg = BusMessage(
        type=BusEvents.InstanceDisposed.type,
        payload=InstanceDisposedPayload(directory=directory),
    )
    for sub in list(wildcard):
        try:
            result = sub(msg)
            if inspect.isawaitable(result):
                await result
        except Exception as e:
            logger.error(f"Bus dispose subscriber error: {e}")


# ---------------------------------------------------------------------------
# Bus — 核心发布/订阅
# ---------------------------------------------------------------------------


class Bus:
    events = BusEvents
    listeners: List[Callable[[BusMessage], Any]] = []
    state = Instance.state(init=BusState, dispose=dispose_bus_state)

    @staticmethod
    def broadcast(msg: BusMessage) -> None:
        """向全局 listeners 广播，整条链路保持 BusMessage 对象"""
        for cb in list(Bus.listeners):
            try:
                cb(msg)
            except Exception as e:
                logger.error(f"Bus listener error: {e}")

    @staticmethod
    async def publish[T](def_: BusEventDef[T], payload: T) -> None:
        """payload 类型由 BusEventDef 泛型参数推导"""
        msg = BusMessage(type=def_.type, payload=payload)

        pending = []
        state = Bus.state()
        for key in [def_.type, "*"]:
            match = state.subscriptions.get(key)
            if match:
                for sub in list(match):
                    result = sub(msg)
                    if inspect.isawaitable(result):
                        pending.append(result)

        Bus.broadcast(msg)

        if pending:
            await asyncio.gather(*pending)

    @staticmethod
    def emit[T](def_: BusEventDef[T], payload: T) -> None:
        """全局广播 typed 事件"""
        Bus.broadcast(BusMessage(type=def_.type, payload=payload))

    @staticmethod
    def on_event(callback: Callable[[BusMessage], Any]) -> Callable[[], None]:
        """注册全局事件监听"""
        Bus.listeners.append(callback)

        def unsub() -> None:
            try:
                Bus.listeners.remove(callback)
            except ValueError:
                pass

        return unsub

    @staticmethod
    def subscribe(
            def_: BusEventDef,
            callback: Subscription,
    ) -> Callable[[], None]:
        """Subscribe to an event"""
        return Bus.raw(def_.type, callback)

    @staticmethod
    def once(
            def_: BusEventDef,
            callback: Callable[[BusMessage], Optional[str]],
    ) -> None:
        """Subscribe to an event once — callback returns 'done' to unsubscribe"""
        unsub_holder: List[Optional[Callable[[], None]]] = [None]

        def _wrapper(msg: BusMessage) -> None:
            result = callback(msg)
            if result and unsub_holder[0]:
                unsub_holder[0]()

        unsub_holder[0] = Bus.subscribe(def_, _wrapper)

    @staticmethod
    def subscribe_all(callback: Subscription) -> Callable[[], None]:
        """Subscribe to all events"""
        return Bus.raw("*", callback)

    @staticmethod
    def raw(type_: str, callback: Subscription) -> Callable[[], None]:
        """Register subscription helper"""
        state = Bus.state()
        if type_ not in state.subscriptions:
            state.subscriptions[type_] = []
        state.subscriptions[type_].append(callback)

        def unsub() -> None:
            subs = state.subscriptions.get(type_)
            if subs is None:
                return
            try:
                subs.remove(callback)
            except ValueError:
                pass

        return unsub

from __future__ import annotations

from collections import defaultdict
from typing import Dict, List

from loguru import logger

from we0_agent.core.session.status import SessionStatus


class BaseSessionDispatcher[T]:
    """Shared busy/idle routing + pending queue for session-targeted payload dispatch."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._pending: Dict[str, List[T]] = defaultdict(list)

    def push(self, session_id: str, payload: T) -> None:
        self._pending[session_id].append(payload)
        logger.info(f"[{self._name}] pushed pending payload -> session={session_id}")

    def drain(self, session_id: str) -> List[T]:
        payloads = self._pending.pop(session_id, [])
        if payloads:
            logger.info(f"[{self._name}] drained {len(payloads)} payload(s) -> session={session_id}")
        return payloads

    def has_pending(self, session_id: str) -> bool:
        return bool(self._pending.get(session_id))

    def pending_count(self, session_id: str) -> int:
        return len(self._pending.get(session_id, []))

    def pending_sessions(self) -> List[str]:
        return [sid for sid, payloads in self._pending.items() if payloads]

    def pending_payloads(self, session_id: str) -> List[T]:
        return list(self._pending.get(session_id, []))

    async def drain_to_session(self, session_id: str) -> None:
        payloads = self.drain(session_id)
        for payload in payloads:
            await self.dispatch_now(session_id, payload)

    async def on_busy(self, session_id: str, payload: T) -> None:
        self.push(session_id, payload)

    async def dispatch_now(self, session_id: str, payload: T) -> None:
        raise NotImplementedError

    async def push_or_resume(self, session_id: str, payload: T) -> None:
        status = SessionStatus.get(session_id)
        if status.type == "busy":
            await self.on_busy(session_id, payload)
            return
        await self.dispatch_now(session_id, payload)

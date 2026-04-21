"""Path 2 — Dream / Consolidation runner.

1:1 with Claude Code's ``P19()`` function (binary offset ~78954270)
and eligibility check ``Ni1()`` (offset ~78954190).

Lock lifecycle (1:1 with CC):
  - acquire: write PID + readback verify
  - dream success: don't touch lock (mtime = acquire time = latest consolidation)
  - dream failure: rollback(priorMtime) → restore old mtime

Dream task is registered with ``agent_manager`` for task panel UI display
(1:1 with CC's ``createDreamTask`` in §5.6).

Usage::

    runner = DreamRunner()
    asyncio.ensure_future(runner.check_and_run(session_id, memory_dir, sessions_dir))
"""
from __future__ import annotations

import time
from loguru import logger

from we0_agent.common.domain.entities.runtime_context import RuntimeLabel
from we0_agent.core.background.agent_manager import BackgroundAgent, agent_manager
from we0_agent.core.memory.consolidate_lock import ConsolidateLock
from we0_agent.core.memory.constants import (
    DREAM_DEFAULT_MIN_HOURS,
    DREAM_DEFAULT_MIN_SESSIONS,
    DREAM_FORK_LABEL,
    DREAM_SCAN_THROTTLE_MS,
)
from we0_agent.core.memory.dream_prompt import build_dream_prompt
from we0_agent.core.memory.fork_launcher import MemoryForkLauncher
from we0_agent.core.memory.session_gate import AutoMemorySessionGate
from we0_agent.core.session.processor import ascending_id
from we0_agent.core.session.runtime_lane import RuntimeGate
from we0_agent.core.session.session import Session


class DreamRunner:
    """Periodic memory consolidation via fork-agent.

    Instantiate once per :meth:`SessionPrompt.loop` invocation.
    Call :meth:`check_and_run` after each completed assistant turn.
    """

    def __init__(self) -> None:
        self._last_scan_time: float = 0

    async def check_and_run(
        self,
        session_id: str,
        memory_dir: str,
        sessions_dir: str,
        *,
        auto_dream_enabled: bool = False,
        min_hours: int = DREAM_DEFAULT_MIN_HOURS,
        min_sessions: int = DREAM_DEFAULT_MIN_SESSIONS,
    ) -> None:
        """Check dream eligibility and fork if appropriate.

        Fire-and-forget safe — all exceptions are caught and logged.
        """
        try:
            await self._check_and_run_inner(
                session_id,
                memory_dir,
                sessions_dir,
                auto_dream_enabled=auto_dream_enabled,
                min_hours=min_hours,
                min_sessions=min_sessions,
            )
        except Exception as exc:
            logger.warning("[AutoDream] failed: {}", exc)

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    async def _check_and_run_inner(
        self,
        session_id: str,
        memory_dir: str,
        sessions_dir: str,
        *,
        auto_dream_enabled: bool,
        min_hours: int,
        min_sessions: int,
    ) -> None:
        # ① Eligibility check (CC Ni1)
        if not auto_dream_enabled:
            return

        row = await Session.get(session_id)
        decision = await RuntimeGate.auto_memory_decision(
            session_id,
            session_row=row,
        )
        if decision is not None:
            logger.debug("[AutoDream] skip — {}", decision.code)
            return
        if not AutoMemorySessionGate.is_enabled(session_id, row):
            logger.debug("[AutoDream] skip — session {} is not auto-memory eligible", session_id)
            return

        lock = ConsolidateLock(memory_dir)

        # ② Time threshold (Ld_ — read mtime)
        last_at = await lock.read_last_consolidated_at()
        hours_since = (time.time() * 1000 - last_at) / 3_600_000
        if hours_since < min_hours:
            return

        # ③ Scan throttle
        now_ms = time.time() * 1000
        if (now_ms - self._last_scan_time) < DREAM_SCAN_THROTTLE_MS:
            logger.debug(
                "[AutoDream] scan throttle — last scan {:.0f}s ago",
                (now_ms - self._last_scan_time) / 1000,
            )
            return
        self._last_scan_time = now_ms

        # ④ Count new sessions since last consolidation
        sessions = await _list_sessions_since(last_at)
        sessions = [s for s in sessions if s != session_id]
        if len(sessions) < min_sessions:
            logger.debug(
                "[AutoDream] skip — {} sessions, need {}",
                len(sessions),
                min_sessions,
            )
            return

        # ⑤ Acquire lock (M79 — write PID + readback verify)
        prior_mtime = await lock.acquire()
        if prior_mtime is None:
            logger.info("[AutoDream] skip — lock held by another dream")
            return

        logger.info(
            "[AutoDream] firing — {:.1f}h since last, {} sessions",
            hours_since,
            len(sessions),
        )

        # ⑥ Register dream as background task + fork
        # 1:1 with CC's createDreamTask (spec §5.6) — task panel shows
        # "dreaming · N sessions" while the fork is running.
        # Wrap in try so any failure between acquire() and start() rolls back.
        try:
            await _start_dream_task(
                parent_session_id=session_id,
                memory_dir=memory_dir,
                sessions_dir=sessions_dir,
                lock=lock,
                prior_mtime=prior_mtime,
                session_count=len(sessions),
            )
        except Exception as exc:
            logger.warning("[AutoDream] start failed, rolling back lock: {}", exc)
            await lock.rollback(prior_mtime)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _list_sessions_since(since_ms: float) -> list[str]:
    """List session IDs that were updated after *since_ms* (epoch-ms).

    Uses the existing Session storage to enumerate sessions.
    ``SessionInfo.time.updated`` is in epoch-ms.
    """
    all_sessions = await Session.list()
    result: list[str] = []
    for s in all_sessions:
        if s.time.updated <= since_ms:
            continue
        if AutoMemorySessionGate.has_parent(s.parent_id):
            continue
        row = await Session.get(s.id)
        if AutoMemorySessionGate.is_enabled(s.id, row):
            result.append(s.id)
    return result


async def _start_dream_task(
    *,
    parent_session_id: str,
    memory_dir: str,
    sessions_dir: str,
    lock: ConsolidateLock,
    prior_mtime: float,
    session_count: int,
) -> None:
    """Register dream as a background agent task and start execution.

    The task panel automatically renders the dream status while running.
    Lock rollback is handled in the on_complete callback on failure.
    """
    prompt = build_dream_prompt(memory_dir, sessions_dir)
    prepared = await MemoryForkLauncher.prepare(
        parent_session_id=parent_session_id,
        memory_dir=memory_dir,
        prompt=prompt,
        fork_label=DREAM_FORK_LABEL,
        runtime_label=RuntimeLabel.DREAM,
        trusted_roots=[sessions_dir],
    )

    # on_complete callback: handle lock lifecycle
    async def _on_dream_complete(agent: BackgroundAgent) -> None:
        if agent.status == "completed":
            # ⑦ Success — do NOT touch lock file.
            # The mtime from acquire()'s writeFile IS the new consolidation time.
            logger.info("[AutoDream] completed")
        else:
            # ⑧ Failure/cancel — rollback lock to priorMtime
            logger.warning("[AutoDream] {} — rolling back lock", agent.status)
            await lock.rollback(prior_mtime)

    # Register with agent_manager for task panel UI
    agent_id = ascending_id("dream")
    agent_manager.register(
        agent_id=agent_id,
        session_id=prepared.session_id,
        parent_session_id=parent_session_id,
        agent_type="dream",
        description=f"dreaming · {session_count} sessions",
        on_complete=_on_dream_complete,
    )

    start_result = await agent_manager.start(
        agent_id,
        MemoryForkLauncher.run(prepared),
    )
    if not start_result.success:
        await MemoryForkLauncher.cleanup(prepared.session_id)
        logger.warning("[AutoDream] failed to start dream task: {}", start_result.error)
        await lock.rollback(prior_mtime)

"""File-based lock for dream/consolidation sessions.

1:1 with Claude Code's consolidate-lock management:
  - ``M79()`` — acquire (write PID + readback verify)
  - ``Ld_()`` — read last consolidated at (mtime)
  - ``kd_(priorMtime)`` — release / rollback

The lock file stores the current **PID** as content. The file's **mtime**
records the last consolidation time. On acquire, the PID is written and
then read back to guard against race conditions.

Lock lifecycle:
  - acquire: write PID → readback verify → return priorMtime
  - dream success: don't touch lock (mtime = acquire time = latest consolidation)
  - dream failure: rollback(priorMtime) → restore old mtime via utimes
  - dream killed: same as failure

Usage::

    lock = ConsolidateLock(memory_dir)
    prior_mtime = await lock.acquire()
    if prior_mtime is None:
        return  # lock held by another dream
    try:
        ...  # run dream
    except Exception:
        await lock.rollback(prior_mtime)
    # on success: do nothing (lock mtime = acquire time)
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import aiofiles

from we0_agent.core.memory.constants import (
    CONSOLIDATE_LOCK_FILE,
    CONSOLIDATE_LOCK_TIMEOUT_MS,
)


def _is_pid_alive(pid: int) -> bool:
    """Check if a process with *pid* is alive. 1:1 with CC's ``yWH()``."""
    try:
        os.kill(pid, 0)
        return True
    except (OSError, PermissionError):
        return False


class ConsolidateLock:
    """Manage the ``.consolidate-lock`` file for dream sessions."""

    def __init__(self, memory_dir: str | Path) -> None:
        self._dir = Path(memory_dir)
        self._path = self._dir / CONSOLIDATE_LOCK_FILE

    @property
    def path(self) -> Path:
        return self._path

    async def read_last_consolidated_at(self) -> float:
        """Return the mtime of the lock file in epoch-ms, or ``0`` if absent.

        1:1 with CC's ``Ld_()``.
        """
        try:
            stat = self._path.stat()
            return stat.st_mtime * 1000
        except OSError:
            return 0.0

    async def acquire(self) -> float | None:
        """Try to acquire the lock. 1:1 with CC's ``M79()``.

        Returns the prior mtime (epoch-ms) on success, or ``None`` if the lock
        is held by another in-progress dream.

        Steps:
          1. Read stat + PID from existing lock file
          2. If lock fresh and PID alive → return None (held)
          3. Write current PID
          4. Readback verify (guard against race)
        """
        mtime: float | None = None
        pid: int | None = None

        # 1. Read existing lock (stat + content) in parallel
        try:
            stat = self._path.stat()
            mtime = stat.st_mtime * 1000
            content = self._path.read_text(encoding="utf-8").strip()
            parsed = int(content)
            pid = parsed if parsed > 0 else None
        except (OSError, ValueError):
            pass

        # 2. If lock exists, not expired, and PID alive → held
        if mtime is not None:
            age_ms = time.time() * 1000 - mtime
            if age_ms < CONSOLIDATE_LOCK_TIMEOUT_MS:
                if pid is not None and _is_pid_alive(pid):
                    return None

        # 3. Write current PID
        self._dir.mkdir(parents=True, exist_ok=True)
        current_pid = os.getpid()
        async with aiofiles.open(self._path, "w", encoding="utf-8") as f:
            await f.write(str(current_pid))

        # 4. Readback verify
        try:
            readback = self._path.read_text(encoding="utf-8").strip()
            if int(readback) != current_pid:
                return None  # another process won the race
        except (OSError, ValueError):
            return None

        return mtime if mtime is not None else 0.0

    async def rollback(self, prior_mtime: float) -> None:
        """Rollback the lock file after a failed dream. 1:1 with CC's ``kd_()``.

        If *prior_mtime* is 0 (no previous lock), delete the file.
        Otherwise, restore the old mtime via ``os.utime``.
        """
        try:
            if prior_mtime == 0.0:
                self._path.unlink(missing_ok=True)
                return
            # Clear content and restore mtime
            async with aiofiles.open(self._path, "w", encoding="utf-8") as f:
                await f.write("")
            seconds = prior_mtime / 1000
            os.utime(self._path, (seconds, seconds))
        except OSError:
            pass  # CC: "rollback failed — next trigger delayed to minHours"


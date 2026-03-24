"""Storage utilities for persisting truncated tool outputs as text files."""
from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from typing import Optional, Self

import aiofiles
from loguru import logger

from we0_agent.common.constants.constants import Constants
from we0_agent.core.path_resolver.project_paths import ProjectPathResolver
from we0_agent.core.path_resolver.path_resolver import PathResolver
from we0_agent.core.utils.lock import Lock


class ToolOutputStorageState:
    """Lazy-initialized storage for full tool outputs, grouped by session id."""

    _instance: Optional[Self] = None
    _base_dir: Optional[Path] = None
    _default_base_dir: Optional[Path] = None
    _cleanup_lock: Optional[asyncio.Lock] = None
    _last_cleanup_at: float = 0.0
    RETENTION_SECONDS = 7 * 24 * 60 * 60
    CLEANUP_INTERVAL_SECONDS = 60 * 60

    @staticmethod
    def _configured_base_dir() -> Path:
        return ProjectPathResolver.current(Constants.PathConstants.We0clawDir).sessions_dir

    @classmethod
    async def get_base_dir(cls) -> Path:
        resolved = PathResolver.resolve_contextual_base_dir(
            configured_base_dir_factory=cls._configured_base_dir,
            current_base_dir=cls._base_dir,
            default_base_dir=cls._default_base_dir,
        )
        cls._base_dir = resolved.base_dir
        cls._default_base_dir = resolved.default_base_dir
        return cls._base_dir

    @classmethod
    async def get_session_dir(cls, session_id: str) -> Path:
        session_dir = PathResolver.scoped_path(
            await cls.get_base_dir(),
            session_id,
            item_id="tool_outputs",
        )
        session_dir.mkdir(parents=True, exist_ok=True)
        return session_dir

    @classmethod
    def normalize_tool_id(cls, tool_id: str) -> str:
        normalized = re.sub(r"[^A-Za-z0-9._-]+", "_", tool_id.strip())
        return normalized or "tool"

    @classmethod
    def _get_cleanup_lock(cls) -> asyncio.Lock:
        if cls._cleanup_lock is None:
            cls._cleanup_lock = asyncio.Lock()
        return cls._cleanup_lock

    @classmethod
    async def get_output_file(cls, session_id: str, tool_id: str) -> Path:
        session_dir = await cls.get_session_dir(session_id)
        return PathResolver.scoped_path(session_dir, cls.normalize_tool_id(tool_id), suffix="txt")

    @classmethod
    async def cleanup_expired(cls, now: Optional[float] = None) -> int:
        base_dir = await cls.get_base_dir()
        if not base_dir.exists():
            return 0
        current = now if now is not None else time.time()
        cutoff = current - cls.RETENTION_SECONDS
        removed = 0

        for session_dir in list(base_dir.iterdir()):
            if not session_dir.is_dir():
                continue

            output_dir = session_dir / "tool_outputs"
            if not output_dir.is_dir():
                continue

            for output_file in list(output_dir.glob("*.txt")):
                try:
                    if output_file.stat().st_mtime >= cutoff:
                        continue
                    output_file.unlink()
                    removed += 1
                except FileNotFoundError:
                    continue

            try:
                next(output_dir.iterdir())
            except StopIteration:
                output_dir.rmdir()
            except FileNotFoundError:
                continue

        return removed

    @classmethod
    async def cleanup_if_due(cls, now: Optional[float] = None) -> int:
        current = now if now is not None else time.time()
        if current - cls._last_cleanup_at < cls.CLEANUP_INTERVAL_SECONDS:
            return 0

        async with cls._get_cleanup_lock():
            current = now if now is not None else time.time()
            if current - cls._last_cleanup_at < cls.CLEANUP_INTERVAL_SECONDS:
                return 0
            removed = await cls.cleanup_expired(now=current)
            cls._last_cleanup_at = current
            if removed:
                logger.info("[tool-output] cleaned {} expired file(s)", removed)
            return removed

    @classmethod
    async def write_output(cls, session_id: str, tool_id: str, content: str) -> Path:
        target = await cls.get_output_file(session_id, tool_id)

        async with await Lock.write(target.as_posix()):
            async with aiofiles.open(target, "w", encoding="utf-8") as f:
                await f.write(content)

        # Keep retention maintenance inside the storage boundary so callers do
        # not need to coordinate separate cleanup scheduling.
        try:
            await cls.cleanup_if_due()
        except Exception as exc:
            logger.warning("[tool-output] cleanup skipped after write: {}", exc)

        return target

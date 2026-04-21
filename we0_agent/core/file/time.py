"""
文件时间管理模块

Per-session read times plus per-file write locks.
All tools that overwrite existing files should run their
assert/read/write/update sequence inside with_lock(filepath, ...)
so concurrent writes to the same file are serialized.
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone
from typing import Awaitable, Callable, Dict, List, Optional

from loguru import logger


class FileTime:
    # {session_id: {filepath: datetime}}
    _read: Dict[str, Dict[str, datetime]] = {}
    # {filepath: asyncio.Lock}
    _locks: Dict[str, asyncio.Lock] = {}

    @staticmethod
    def read(session_id: str, file: str) -> None:
        """记录文件读取时间"""
        logger.info(f"FileTime.read session_id={session_id} file={file}")
        if session_id not in FileTime._read:
            FileTime._read[session_id] = {}
        FileTime._read[session_id][file] = datetime.now(timezone.utc)

    @staticmethod
    def get(session_id: str, file: str) -> Optional[datetime]:
        """获取文件读取时间"""
        return FileTime._read.get(session_id, {}).get(file)

    @staticmethod
    def recent_reads(session_id: str, limit: int = 5) -> List[str]:
        """Return most recently read files for a session, newest first."""
        if limit <= 0:
            return []

        reads = FileTime._read.get(session_id, {})
        ordered = sorted(
            reads.items(),
            key=lambda item: item[1],
            reverse=True,
        )
        return [filepath for filepath, _timestamp in ordered[:limit]]

    @staticmethod
    async def with_lock[T](filepath: str, fn: Callable[[], Awaitable[T]]) -> T:
        """对文件加锁执行操作，防止并发写入。

        Python 用 asyncio.Lock 替代 Promise 链式锁。
        """
        if filepath not in FileTime._locks:
            FileTime._locks[filepath] = asyncio.Lock()
        lock = FileTime._locks[filepath]
        async with lock:
            try:
                return await fn()
            finally:
                # 如果没有其他人等待这把锁，清理掉
                if not lock.locked():
                    FileTime._locks.pop(filepath, None)

    @staticmethod
    async def assert_read(session_id: str, filepath: str) -> None:
        """断言文件已被读取且未被外部修改。

        Raises:
            RuntimeError: 文件未被读取过，或读取后被外部修改
        """
        time = FileTime.get(session_id, filepath)
        if time is None:
            raise RuntimeError(
                f"You must read file {filepath} before overwriting it. "
                f"Use the Read tool first"
            )

        try:
            stat = os.stat(filepath)
            mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
        except OSError:
            return

        # 允许 50ms 容差 (Windows NTFS 时间戳模糊性 / 异步刷新)
        tolerance_seconds = 0.05
        if mtime.timestamp() > time.timestamp() + tolerance_seconds:
            raise RuntimeError(
                f"File {filepath} has been modified since it was last read.\n"
                f"Last modification: {mtime.isoformat()}\n"
                f"Last read: {time.isoformat()}\n\n"
                f"Please read the file again before modifying it."
            )

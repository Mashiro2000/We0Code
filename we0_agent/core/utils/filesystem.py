import asyncio
import glob as glob_module
import json
import os
import platform
from pathlib import Path
from typing import Any, AsyncIterator, Optional

import aiofiles
from loguru import logger


class Filesystem:

    @staticmethod
    async def exists(p: str) -> bool:
        """
        检查路径是否存在

        Args:
            p: 文件或目录路径

        Returns:
            是否存在
        """
        try:
            path = Path(p)
            return await asyncio.to_thread(path.exists)
        except Exception as e:
            logger.error(f"{type(e).__name__}: {e}")
            return False

    @staticmethod
    async def is_dir(p: str) -> bool:
        """
        检查路径是否为目录

        Args:
            p: 路径

        Returns:
            是否为目录
        """
        try:
            path = Path(p)
            return await asyncio.to_thread(path.is_dir)
        except Exception as e:
            logger.error(f"{type(e).__name__}: {e}")
            return False

    @staticmethod
    def normalize_path(p: str) -> str:
        """
        在 Windows 上，使用文件系统规范化路径的大小写。
        这是必需的，因为 Windows 路径不区分大小写，但 LSP 服务器
        可能返回与我们发送给它们的路径大小写不同的路径。

        Args:
            p: 路径

        Returns:
            规范化后的路径
        """
        if platform.system() != "Windows":
            return p
        try:
            # os.path.realpath 在 Windows 上会返回规范化的大小写路径
            return os.path.realpath(p)
        except Exception as e:
            logger.error(f"{type(e).__name__}: {e}")
            return p

    @staticmethod
    def overlaps(a: str, b: str) -> bool:
        """
        检查两个路径是否重叠

        Args:
            a: 路径 A
            b: 路径 B

        Returns:
            是否重叠
        """
        rel_a = os.path.relpath(b, a)
        rel_b = os.path.relpath(a, b)
        return not rel_a or not rel_a.startswith("..") or not rel_b or not rel_b.startswith("..")

    @staticmethod
    def contains(parent: str, child: str) -> bool:
        """
        检查父路径是否包含子路径

        Args:
            parent: 父路径
            child: 子路径

        Returns:
            是否包含
        """
        return not os.path.relpath(child, parent).startswith("..")

    @staticmethod
    async def find_up(target: str, start: str, stop: Optional[str] = None) -> list[str]:
        """
        从起始目录向上查找目标文件/目录

        Args:
            target: 目标文件/目录名
            start: 起始目录
            stop: 停止目录（可选）

        Returns:
            找到的路径列表
        """
        current = start
        result = []
        while True:
            search = os.path.join(current, target)
            if await Filesystem.exists(search):
                result.append(search)
            if stop == current:
                break
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent
        return result

    @staticmethod
    async def up(targets: list[str], start: str, stop: Optional[str] = None) -> AsyncIterator[str]:
        """
        从起始目录向上查找多个目标文件/目录（异步生成器）

        Args:
            targets: 目标文件/目录名列表
            start: 起始目录
            stop: 停止目录（可选）

        Yields:
            找到的路径
        """
        current = start
        while True:
            for target in targets:
                search = os.path.join(current, target)
                if await Filesystem.exists(search):
                    yield search
            if stop == current:
                break
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent

    @staticmethod
    async def read_text(p: str | Path) -> str:
        async with aiofiles.open(p, encoding="utf-8") as f:
            return await f.read()

    @staticmethod
    async def read_bytes(p: str | Path) -> bytes:
        async with aiofiles.open(p, mode="rb") as f:
            return await f.read()

    @staticmethod
    async def read_json(p: str | Path) -> Any:
        return json.loads(await Filesystem.read_text(p))

    @staticmethod
    async def glob_up(pattern: str, start: str, stop: Optional[str] = None) -> list[str]:
        """
        从起始目录向上使用 glob 模式查找文件

        Args:
            pattern: glob 模式
            start: 起始目录
            stop: 停止目录（可选）

        Returns:
            匹配的文件路径列表
        """
        current = start
        result = []
        while True:
            try:
                # 使用 glob 在当前目录查找
                matches = await asyncio.to_thread(
                    glob_module.glob,
                    pattern,
                    root_dir=current,
                    recursive=True
                )
                # 转换为绝对路径
                for match in matches:
                    if not isinstance(match, str):
                        continue
                    abs_path = os.path.join(current, match)
                    if os.path.isfile(abs_path):
                        result.append(abs_path)
            except Exception as e:
                logger.error(f"{type(e).__name__}: {e}")
            if stop == current:
                break
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent
        return result

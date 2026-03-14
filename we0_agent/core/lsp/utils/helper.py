"""
LSP 服务器辅助工具函数
"""
import asyncio
import os
import shutil
from typing import Optional

from loguru import logger

from we0_agent.core.lsp.protocol import RootFunction
from we0_agent.core.project.instance import Instance
from we0_agent.core.utils.filesystem import Filesystem


async def path_exists(p: str) -> bool:
    """
    检查路径是否存在

    Args:
        p: 路径

    Returns:
        如果路径存在返回 True，否则返回 False
    """
    return await Filesystem.exists(p)


def nearest_root(include_patterns: list[str], exclude_patterns: Optional[list[str]] = None) -> RootFunction:
    """
    创建一个查找最近项目根目录的函数（工厂函数）

    查找逻辑：
    1. 如果提供了 exclude_patterns，先检查是否在排除目录中
       - 如果找到排除模式，返回 None（表示不支持这个文件）
    2. 向上查找 include_patterns 中的任意一个文件
       - 如果找到，返回该文件所在的目录作为项目根
       - 如果没找到，返回 Instance.directory 作为默认根目录

    Args:
        include_patterns: 包含的文件模式列表（如 ["package.json", "pyproject.toml"]）
        exclude_patterns: 排除的文件模式列表（可选）

    Returns:
        一个 RootFunction，接收文件路径，返回项目根目录或 None

    """

    async def find_root(file: str) -> Optional[str]:
        """
        查找指定文件的项目根目录

        Args:
            file: 文件路径

        Returns:
            项目根目录路径，如果在排除目录中则返回 None
        """

        start_dir = os.path.dirname(file)
        stop_dir = Instance.directory()

        # 1. 检查排除模式（如果有）
        if exclude_patterns:
            # 使用 Filesystem.up() 向上查找排除模式
            async for _ in Filesystem.up(exclude_patterns, start_dir, stop_dir):
                # 如果找到了排除模式，说明这个文件在排除目录中
                # 返回 None 表示不支持这个文件
                return None

        # 2. 查找包含模式
        async for included_file in Filesystem.up(include_patterns, start_dir, stop_dir):
            # 找到了第一个匹配的文件，返回它的目录作为项目根
            return os.path.dirname(included_file)

        # 3. 没有找到任何匹配，返回 Instance.directory 作为默认根目录
        return Instance.directory()

    return find_root


async def bun_resolve(module: str, cwd: str) -> Optional[str]:
    """
    使用 bun -e require.resolve() 解析 Node 模块路径，等价于 TS 的 Bun.resolve()

    bun 的 require.resolve 自带全局模块解析能力（包括 bun global、npm global 等），
    比手动向上递归查找 node_modules 覆盖面更广。

    Args:
        module: 要解析的模块路径（如 "typescript/lib/tsserver.js"）
        cwd: 解析的起始目录

    Returns:
        模块的绝对路径，如果解析失败返回 None
    """
    bun_binary = await asyncio.to_thread(shutil.which, "bun")
    if not bun_binary:
        logger.debug("bun not found, cannot resolve module")
        return None

    script = f"console.log(require.resolve('{module}'))"

    try:
        proc = await asyncio.create_subprocess_exec(
            bun_binary, "-e", script,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=5.0)

        if proc.returncode == 0 and stdout:
            resolved = stdout.decode("utf-8").strip()
            if resolved and os.path.exists(resolved):
                logger.debug(f"bun_resolve {module} -> {resolved}")
                return resolved

        logger.debug(f"bun_resolve {module} failed (rc={proc.returncode})")
        return None
    except asyncio.TimeoutError:
        logger.warning(f"bun_resolve {module} timed out")
        return None
    except Exception as e:
        logger.debug(f"bun_resolve {module} error: {e}")
        return None

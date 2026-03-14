"""
Pyright LSP 服务器实现
"""
import asyncio
import os
import platform
import shutil
from typing import Optional

from loguru import logger

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import get_settings
from we0_agent.core.lsp.protocol import LSPServerInfo, Handle
from we0_agent.core.lsp.utils.helper import nearest_root, path_exists, bun_resolve

settings = get_settings()


class PyrightServer:
    """
    Pyright LSP 服务器
    """

    @property
    def id(self) -> str:
        """LSP 服务器 ID"""
        return "pyright"

    @property
    def extensions(self) -> list[str]:
        """支持的文件扩展名"""
        return [".py", ".pyi"]

    @property
    def is_global(self) -> Optional[bool]:
        """是否为全局服务器"""
        return None

    @property
    def root(self):
        """
        项目根目录查找函数
        """
        return nearest_root([
            "pyproject.toml",
            "setup.py",
            "setup.cfg",
            "requirements.txt",
            "Pipfile",
            "pyrightconfig.json"
        ])

    async def spawn(self, root: str) -> Optional[Handle]:
        """
        启动 Pyright LSP 服务器

        Args:
            root: 项目根目录

        Returns:
            Handle 或 None（如果无法启动）
        """

        # 1. 查找 pyright-langserver 二进制文件
        binary = await asyncio.to_thread(shutil.which, "pyright-langserver")
        args = []

        if not binary:
            # 2. 尝试 bun resolve 查找（覆盖全局安装等场景）
            resolved_js = await bun_resolve("pyright/dist/pyright-langserver.js", root)
            if resolved_js:
                bun_binary = await asyncio.to_thread(shutil.which, "bun")
                if bun_binary:
                    binary = bun_binary
                    args.extend(["run", resolved_js])

        if not binary:
            # 3. 如果没有找到二进制，尝试使用安装在 BinPath 中的 pyright
            js_path = os.path.join(
                Constants.PathConstants.BinPath,
                "node_modules",
                "pyright",
                "dist",
                "pyright-langserver.js"
            )

            if not await path_exists(js_path):
                # 3. 如果 pyright 也不存在，检查是否允许下载
                if settings.lsp_disable_download:
                    logger.info("pyright not found and download is disabled")
                    return None

                # 4. 下载并安装 pyright
                logger.info("installing pyright via bun...")

                # 查找 bun 可执行文件
                bun_binary = await asyncio.to_thread(shutil.which, "bun")
                if not bun_binary:
                    logger.error("bun not found, cannot install pyright")
                    return None

                # 确保 BinPath 目录存在
                await asyncio.to_thread(os.makedirs, Constants.PathConstants.BinPath, exist_ok=True)

                # 使用 bun 安装 pyright
                proc = await asyncio.create_subprocess_exec(
                    bun_binary, "install", "pyright",
                    cwd=Constants.PathConstants.BinPath,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env={**os.environ, "BUN_BE_BUN": "1"}
                )
                await proc.wait()

                if proc.returncode != 0:
                    logger.error("failed to install pyright")
                    return None

                logger.info("pyright installed successfully")

            # 5. 使用 bun 运行 pyright-langserver.js
            bun_binary = await asyncio.to_thread(shutil.which, "bun")
            if not bun_binary:
                logger.error("bun not found, cannot run pyright")
                return None

            binary = bun_binary
            args.extend(["run", js_path])

        # 6. 添加 --stdio 参数
        args.append("--stdio")

        # 7. 检测 Python 虚拟环境
        initialization = {}

        # 候选虚拟环境路径（按优先级）
        potential_venv_paths = [
            os.environ.get("VIRTUAL_ENV"),  # 环境变量中的虚拟环境
            os.path.join(root, ".venv"),  # 项目根目录下的 .venv
            os.path.join(root, "venv")  # 项目根目录下的 venv
        ]

        # 过滤掉 None
        potential_venv_paths = [p for p in potential_venv_paths if p is not None]

        # 查找第一个存在的 Python 可执行文件
        for venv_path in potential_venv_paths:
            is_windows = platform.system() == "Windows"
            if is_windows:
                potential_python_path = os.path.join(venv_path, "Scripts", "python.exe")
            else:
                potential_python_path = os.path.join(venv_path, "bin", "python")

            if await path_exists(potential_python_path):
                initialization["pythonPath"] = potential_python_path
                logger.info(f"found python virtual environment: {potential_python_path}")
                break

        # 8. 启动 pyright-langserver 进程
        logger.info(f"spawning pyright-langserver: {binary} {' '.join(args)}")

        # 注意：与 TS 一致，不捕获异常，让异常直接抛出
        process = await asyncio.create_subprocess_exec(
            binary, *args,
            cwd=root,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={**os.environ, "BUN_BE_BUN": "1"}
        )

        return Handle(
            process=process,
            initialization=initialization
        )


# 导出 Pyright 服务器实例
Pyright: LSPServerInfo = PyrightServer()

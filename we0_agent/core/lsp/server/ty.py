"""
Ty LSP 服务器实现
"""
import asyncio
import os
import platform
import shutil
from typing import Optional

from loguru import logger

from we0_agent.common.settings.settings import get_settings
from we0_agent.core.lsp.protocol import LSPServerInfo, Handle
from we0_agent.core.lsp.utils.helper import nearest_root, path_exists

settings = get_settings()


class TyServer:
    """
    Ty LSP 服务器
    """

    @property
    def id(self) -> str:
        """LSP 服务器 ID"""
        return "ty"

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
            "ty.toml",
            "setup.py",
            "setup.cfg",
            "requirements.txt",
            "Pipfile",
            "pyrightconfig.json"
        ])

    async def spawn(self, root: str) -> Optional[Handle]:
        """
        启动 Ty LSP 服务器

        Args:
            root: 项目根目录

        Returns:
            Handle 或 None（如果无法启动）
        """

        # 1. 检查 Feature Flag
        if not settings.lsp_experimental_ty:
            logger.info("ty LSP is disabled (experimental feature flag not set)")
            return None

        # 2. 查找 ty 二进制文件（系统级别）
        binary = await asyncio.to_thread(shutil.which, "ty")

        # 3. 检测 Python 虚拟环境
        initialization = {}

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

        # 4. 如果系统中没找到 ty，尝试在虚拟环境中查找
        if not binary:
            for venv_path in potential_venv_paths:
                is_windows = platform.system() == "Windows"
                if is_windows:
                    potential_ty_path = os.path.join(venv_path, "Scripts", "ty.exe")
                else:
                    potential_ty_path = os.path.join(venv_path, "bin", "ty")

                if await path_exists(potential_ty_path):
                    binary = potential_ty_path
                    logger.info(f"found ty in virtual environment: {binary}")
                    break

        # 5. 如果还是没找到 ty，返回 None
        if not binary:
            logger.error("ty not found, please install ty first")
            return None

        # 6. 启动 ty server 进程
        logger.info(f"spawning ty server: {binary} server")

        process = await asyncio.create_subprocess_exec(
            binary, "server",
            cwd=root,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=os.environ
        )

        return Handle(
            process=process,
            initialization=initialization
        )


Ty: LSPServerInfo = TyServer()

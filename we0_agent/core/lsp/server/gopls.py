"""
Gopls LSP 服务器实现
"""
import asyncio
import os
import platform
import shutil
from typing import Optional

from loguru import logger

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.lsp.protocol import LSPServerInfo, Handle
from we0_agent.core.lsp.utils.helper import nearest_root


class GoplsServer:

    @property
    def id(self) -> str:
        """LSP 服务器 ID"""
        return "gopls"

    @property
    def extensions(self) -> list[str]:
        """支持的文件扩展名"""
        return [".go"]

    @property
    def is_global(self) -> Optional[bool]:
        """是否为全局服务器"""
        return None

    @property
    def root(self):
        async def find_root(file: str) -> Optional[str]:
            """
            查找 Go 项目根目录

            Args:
                file: 文件路径

            Returns:
                项目根目录，如果找不到返回 None
            """
            # 1. 优先查找 go.work
            work_root_fn = nearest_root(["go.work"])
            work_root = await work_root_fn(file)
            if work_root:
                return work_root

            # 2. 如果没有 go.work，查找 go.mod 或 go.sum
            mod_root_fn = nearest_root(["go.mod", "go.sum"])
            return await mod_root_fn(file)

        return find_root

    async def spawn(self, root: str) -> Optional[Handle]:
        binary = await self._which_in_paths("gopls", [
            os.environ.get("PATH", ""),
            Constants.PathConstants.bin_path
        ])

        # 2. 如果没找到，尝试安装
        if not binary:
            # 检查是否有 go 命令
            go_binary = await asyncio.to_thread(shutil.which, "go")
            if not go_binary:
                logger.info("go command not found, cannot install gopls")
                return None

            # 检查是否允许下载
            if SettingsStore.current().lsp_disable_download:
                logger.info("gopls not found and download is disabled")
                return None

            # 安装 gopls
            logger.info("installing gopls via go install")

            # 确保 bin_path 目录存在
            await asyncio.to_thread(os.makedirs, Constants.PathConstants.bin_path, exist_ok=True)

            proc = await asyncio.create_subprocess_exec(
                go_binary, "install", "golang.org/x/tools/gopls@latest",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={
                    **os.environ,
                    "GOBIN": Constants.PathConstants.bin_path
                }
            )
            exit_code = await proc.wait()

            if exit_code != 0:
                logger.error("failed to install gopls")
                return None

            # 构建二进制路径
            ext = ".exe" if platform.system() == "Windows" else ""
            binary = os.path.join(Constants.PathConstants.bin_path, f"gopls{ext}")

            logger.info(f"installed gopls: {binary}")

        # 3. 启动 gopls 服务器
        logger.info(f"spawning gopls: {binary}")

        process = await asyncio.create_subprocess_exec(
            binary,
            cwd=root,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )

        return Handle(
            process=process,
            initialization=None
        )

    @staticmethod
    async def _which_in_paths(cmd: str, paths: list[str]) -> Optional[str]:
        """
        在多个路径中查找命令

        Args:
            cmd: 命令名称
            paths: 路径列表

        Returns:
            找到的命令路径，如果找不到返回 None
        """
        # 合并所有路径
        combined_path = os.pathsep.join([p for p in paths if p])

        # 在合并后的路径中查找
        result = await asyncio.to_thread(
            shutil.which,
            cmd,
            path=combined_path
        )
        return result if isinstance(result, str) else None


# 导出 Gopls 服务器实例
Gopls: LSPServerInfo = GoplsServer()

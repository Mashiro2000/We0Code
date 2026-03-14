"""
Bash LSP 服务器实现
"""
import asyncio
import os
import shutil
from typing import Optional

from loguru import logger

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import get_settings
from we0_agent.core.lsp.protocol import LSPServerInfo, Handle
from we0_agent.core.lsp.utils.helper import path_exists, bun_resolve
from we0_agent.core.project.instance import Instance

settings = get_settings()


class BashServer:
    """
    Bash LSP 服务器
    """

    @property
    def id(self) -> str:
        """LSP 服务器 ID"""
        return "bash"

    @property
    def extensions(self) -> list[str]:
        """支持的文件扩展名"""
        return [".sh", ".bash", ".zsh", ".ksh"]

    @property
    def is_global(self) -> Optional[bool]:
        """是否为全局服务器"""
        return None

    @property
    def root(self):
        """
        项目根目录查找函数

        Bash 服务器总是使用实例目录作为根目录
        """
        async def get_root(_file: str) -> str:
            """file 参数用于符合 RootFunction 签名，但 Bash 服务器不需要使用它"""
            return Instance.directory()

        return get_root

    async def spawn(self, root: str) -> Optional[Handle]:
        """
        启动 Bash LSP 服务器

        Args:
            root: 项目根目录

        Returns:
            Handle 或 None（如果无法启动）
        """

        # 1. 查找 bash-language-server 二进制文件
        binary = await asyncio.to_thread(shutil.which, "bash-language-server")
        args = []

        if not binary:
            # 2. 尝试 bun resolve 查找（覆盖全局安装等场景）
            resolved_js = await bun_resolve("bash-language-server/out/cli.js", Instance.directory())
            if resolved_js:
                bun_binary = await asyncio.to_thread(shutil.which, "bun")
                if bun_binary:
                    binary = bun_binary
                    args.extend(["run", resolved_js])

        if not binary:
            # 3. 如果没有找到二进制，尝试使用安装在 BinPath 中的 bash-language-server
            js_path = os.path.join(
                Constants.PathConstants.BinPath,
                "node_modules",
                "bash-language-server",
                "out",
                "cli.js"
            )

            if not await path_exists(js_path):
                # 3. 如果 bash-language-server 也不存在，检查是否允许下载
                if settings.lsp_disable_download:
                    logger.info("bash-language-server not found and download is disabled")
                    return None

                # 4. 下载并安装 bash-language-server
                logger.info("installing bash-language-server via bun...")

                # 查找 bun 可执行文件
                bun_binary = await asyncio.to_thread(shutil.which, "bun")
                if not bun_binary:
                    logger.error("bun not found, cannot install bash-language-server")
                    return None

                # 确保 BinPath 目录存在
                await asyncio.to_thread(os.makedirs, Constants.PathConstants.BinPath, exist_ok=True)

                # 使用 bun 安装 bash-language-server
                proc = await asyncio.create_subprocess_exec(
                    bun_binary, "install", "bash-language-server",
                    cwd=Constants.PathConstants.BinPath,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env={**os.environ, "BUN_BE_BUN": "1"}
                )
                await proc.wait()

                if proc.returncode != 0:
                    logger.error("failed to install bash-language-server")
                    return None

                logger.info("bash-language-server installed successfully")

            # 5. 使用 bun 运行 cli.js
            bun_binary = await asyncio.to_thread(shutil.which, "bun")
            if not bun_binary:
                logger.error("bun not found, cannot run bash-language-server")
                return None

            binary = bun_binary
            args.extend(["run", js_path])

        # 6. 添加 start 参数
        args.append("start")

        # 7. 启动 bash-language-server 进程
        logger.info(f"spawning bash-language-server: {binary} {' '.join(args)}")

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
            initialization=None
        )


# 导出 Bash 服务器实例
Bash: LSPServerInfo = BashServer()

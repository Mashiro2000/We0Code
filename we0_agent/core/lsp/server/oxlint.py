"""
Oxlint LSP 服务器实现
"""
import asyncio
import os
import platform
import shutil
from typing import Optional

from loguru import logger

from we0_agent.core.lsp.protocol import LSPServerInfo, Handle
from we0_agent.core.lsp.utils.helper import nearest_root
from we0_agent.core.project.instance import Instance
from we0_agent.core.utils.filesystem import Filesystem


class OxlintServer:
    """
    Oxlint LSP 服务器
    """

    @property
    def id(self) -> str:
        """LSP 服务器 ID"""
        return "oxlint"

    @property
    def extensions(self) -> list[str]:
        """支持的文件扩展名"""
        return [".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".vue", ".astro", ".svelte"]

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
            ".oxlintrc.json",
            "package-lock.json",
            "bun.lockb",
            "bun.lock",
            "pnpm-lock.yaml",
            "yarn.lock",
            "package.json"
        ])

    async def spawn(self, root: str) -> Optional[Handle]:
        """
        启动 Oxlint LSP 服务器

        Args:
            root: 项目根目录

        Returns:
            Handle 或 None（如果无法启动）
        """

        # 1. 检查平台，确定扩展名
        ext = ".cmd" if platform.system() == "Windows" else ""

        # 2. 定义目标路径
        server_target = os.path.join("node_modules", ".bin", f"oxc_language_server{ext}")
        lint_target = os.path.join("node_modules", ".bin", f"oxlint{ext}")

        # 3. 定义 resolveBin 函数
        async def resolve_bin(target: str) -> Optional[str]:
            """
            向上查找二进制文件

            """
            # 先检查本地路径
            local_bin = os.path.join(root, target)
            if await Filesystem.exists(local_bin):
                return local_bin

            # 向上查找
            async for _found in Filesystem.up([target], root, Instance.worktree()):
                return _found  # 返回第一个找到的

            return None

        # 4. 查找 oxlint 二进制
        lint_bin = await resolve_bin(lint_target)

        # 如果本地没找到，尝试系统级别
        if not lint_bin:
            found = await asyncio.to_thread(shutil.which, "oxlint")
            if found:
                lint_bin = found

        # 5. 如果找到 oxlint，检查是否支持 --lsp
        if lint_bin:
            try:
                # 运行 oxlint --help 并读取输出
                proc = await asyncio.create_subprocess_exec(
                    lint_bin, "--help",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE
                )
                stdout, _ = await proc.communicate()
                help_text = stdout.decode('utf-8', errors='ignore')

                # 如果支持 --lsp 模式，使用 oxlint --lsp
                if "--lsp" in help_text:
                    logger.info(f"spawning oxlint with --lsp: {lint_bin}")

                    process = await asyncio.create_subprocess_exec(
                        lint_bin, "--lsp",
                        cwd=root,
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE
                    )

                    return Handle(
                        process=process,
                        initialization=None
                    )
            except Exception as e:
                logger.warning(f"failed to check oxlint --help: {e}")

        # 6. 降级到 oxc_language_server
        server_bin = await resolve_bin(server_target)

        if not server_bin:
            found = await asyncio.to_thread(shutil.which, "oxc_language_server")
            if found:
                server_bin = found

        # 7. 如果找到 oxc_language_server，启动它
        if server_bin:
            logger.info(f"spawning oxc_language_server: {server_bin}")

            process = await asyncio.create_subprocess_exec(
                server_bin,
                cwd=root,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )

            return Handle(
                process=process,
                initialization=None
            )

        # 8. 都没找到，返回 None
        logger.info("oxlint not found, please install oxlint")
        return None


# 导出 Oxlint 服务器实例
Oxlint: LSPServerInfo = OxlintServer()

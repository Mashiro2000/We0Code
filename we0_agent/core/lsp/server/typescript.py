import asyncio
import os
import shutil
from typing import Optional

from loguru import logger

from we0_agent.core.lsp.protocol import LSPServerInfo, Handle
from we0_agent.core.lsp.utils.helper import nearest_root, bun_resolve
from we0_agent.core.project.instance import Instance


class TypescriptServer:
    """
    Typescript LSP 服务器
    """

    @property
    def id(self) -> str:
        """LSP 服务器 ID"""
        return "typescript"

    @property
    def extensions(self) -> list[str]:
        """支持的文件扩展名"""
        return [".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts"]

    @property
    def is_global(self) -> Optional[bool]:
        """是否为全局服务器"""
        return None

    @property
    def root(self):
        """
        项目根目录查找函数

        查找包含锁文件的目录，但排除 Deno 项目
        """
        return nearest_root(
            include_patterns=[
                "package-lock.json",
                "bun.lockb",
                "bun.lock",
                "pnpm-lock.yaml",
                "yarn.lock"
            ],
            exclude_patterns=[
                "deno.json",
                "deno.jsonc"
            ]
        )

    async def spawn(self, root: str) -> Optional[Handle]:
        """
        启动 Typescript LSP 服务器

        Args:
            root: 项目根目录

        Returns:
            Handle 或 None（如果无法启动）
        """

        tsserver_path = await bun_resolve("typescript/lib/tsserver.js", Instance.directory())

        logger.info(f"typescript server tsserver path: {tsserver_path}")

        if not tsserver_path:
            logger.info("tsserver.js not found, cannot start typescript-language-server")
            return None

        # 2. 查找 bun 可执行文件
        bun_binary = await asyncio.to_thread(shutil.which, "bun")
        if not bun_binary:
            logger.error("bun not found, cannot run typescript-language-server")
            return None

        args = ["x", "typescript-language-server", "--stdio"]

        logger.info(f"spawning typescript-language-server: {bun_binary} {' '.join(args)}")

        process = await asyncio.create_subprocess_exec(
            bun_binary, *args,
            cwd=root,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={**os.environ, "BUN_BE_BUN": "1"}
        )

        return Handle(
            process=process,
            initialization={
                "tsserver": {
                    "path": tsserver_path
                }
            }
        )


# 导出 Typescript 服务器实例
Typescript: LSPServerInfo = TypescriptServer()

import asyncio
import os
import shutil
from typing import Optional

from loguru import logger

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import get_settings
from we0_agent.core.lsp.protocol import LSPServerInfo, Handle
from we0_agent.core.lsp.utils.helper import nearest_root, path_exists, bun_resolve
from we0_agent.core.project.instance import Instance

settings = get_settings()


class VueServer:
    """
    Vue LSP 服务器
    """

    @property
    def id(self) -> str:
        """LSP 服务器 ID"""
        return "vue"

    @property
    def extensions(self) -> list[str]:
        """支持的文件扩展名"""
        return [".vue"]

    @property
    def is_global(self) -> Optional[bool]:
        """是否为全局服务器"""
        return None

    @property
    def root(self):
        """
        项目根目录查找函数

        查找包含锁文件的目录
        """
        return nearest_root([
            "package-lock.json",
            "bun.lockb",
            "bun.lock",
            "pnpm-lock.yaml",
            "yarn.lock"
        ])

    async def spawn(self, root: str) -> Optional[Handle]:
        """
        启动 Vue LSP 服务器

        Args:
            root: 项目根目录

        Returns:
            Handle 或 None（如果无法启动）
        """

        # 1. 查找 vue-language-server 二进制文件
        binary = await asyncio.to_thread(shutil.which, "vue-language-server")
        args = []

        if not binary:
            # 2. 尝试 bun resolve 查找（覆盖全局安装等场景）
            resolved_js = await bun_resolve("@vue/language-server/bin/vue-language-server.js", Instance.directory())
            if resolved_js:
                bun_binary = await asyncio.to_thread(shutil.which, "bun")
                if bun_binary:
                    binary = bun_binary
                    args.extend(["run", resolved_js])

        if not binary:
            # 3. 如果没有找到二进制，尝试使用安装在 BinPath 中的 @vue/language-server
            js_path = os.path.join(
                Constants.PathConstants.BinPath,
                "node_modules",
                "@vue",
                "language-server",
                "bin",
                "vue-language-server.js"
            )

            if not await path_exists(js_path):
                # 3. 如果 @vue/language-server 也不存在，检查是否允许下载
                if settings.lsp_disable_download:
                    logger.info("@vue/language-server not found and download is disabled")
                    return None

                # 4. 下载并安装 @vue/language-server
                logger.info("installing @vue/language-server via bun...")

                # 查找 bun 可执行文件
                bun_binary = await asyncio.to_thread(shutil.which, "bun")
                if not bun_binary:
                    logger.error("bun not found, cannot install @vue/language-server")
                    return None

                # 确保 BinPath 目录存在
                await asyncio.to_thread(os.makedirs, Constants.PathConstants.BinPath, exist_ok=True)

                # 使用 bun 安装 @vue/language-server
                proc = await asyncio.create_subprocess_exec(
                    bun_binary, "install", "@vue/language-server",
                    cwd=Constants.PathConstants.BinPath,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env={**os.environ, "BUN_BE_BUN": "1"}
                )
                await proc.wait()

                if proc.returncode != 0:
                    logger.error("failed to install @vue/language-server")
                    return None

                logger.info("@vue/language-server installed successfully")

            # 5. 使用 bun 运行 vue-language-server.js
            bun_binary = await asyncio.to_thread(shutil.which, "bun")
            if not bun_binary:
                logger.error("bun not found, cannot run @vue/language-server")
                return None

            binary = bun_binary
            args.extend(["run", js_path])

        # 6. 添加 --stdio 参数
        args.append("--stdio")

        # 7. 启动 vue-language-server 进程
        logger.info(f"spawning vue-language-server: {binary} {' '.join(args)}")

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
            initialization={}
        )


# 导出 Vue 服务器实例
Vue: LSPServerInfo = VueServer()

"""
ESLint LSP 服务器实现
"""
import asyncio
import os
import platform
import shutil
from typing import Optional

import aiofiles
import httpx
from loguru import logger

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import get_settings
from we0_agent.core.lsp.protocol import LSPServerInfo, Handle
from we0_agent.core.lsp.utils.helper import nearest_root, bun_resolve
from we0_agent.core.project.instance import Instance
from we0_agent.core.utils.archive import Archive

settings = get_settings()


class ESLintServer:
    """
    ESLint LSP 服务器
    """

    @property
    def id(self) -> str:
        """LSP 服务器 ID"""
        return "eslint"

    @property
    def extensions(self) -> list[str]:
        """支持的文件扩展名"""
        return [".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".vue"]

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
            "package-lock.json",
            "bun.lockb",
            "bun.lock",
            "pnpm-lock.yaml",
            "yarn.lock"
        ])

    async def spawn(self, root: str) -> Optional[Handle]:
        """
        启动 ESLint LSP 服务器

        Args:
            root: 项目根目录

        Returns:
            Handle 或 None（如果无法启动）
        """

        eslint_path = await bun_resolve("eslint", Instance.directory())

        if not eslint_path:
            logger.info("eslint not found in project, cannot start eslint-language-server")
            return None

        logger.info("spawning eslint server")

        # 2. 检查服务器文件是否存在
        server_path = os.path.join(
            Constants.PathConstants.BinPath,
            "vscode-eslint",
            "server",
            "out",
            "eslintServer.js"
        )

        # 3. 如果服务器文件不存在，下载并构建
        if not await asyncio.to_thread(os.path.isfile, server_path):
            # 检查是否允许下载
            if settings.lsp_disable_download:
                logger.info("vscode-eslint not found and download is disabled")
                return None

            logger.info("downloading and building VS Code ESLint server")

            # 下载 vscode-eslint
            try:
                async with httpx.AsyncClient(timeout=300.0) as client:
                    response = await client.get(
                        "https://github.com/microsoft/vscode-eslint/archive/refs/heads/main.zip"
                    )
                    if response.status_code != 200:
                        logger.error(f"failed to download vscode-eslint: HTTP {response.status_code}")
                        return None

                    # 写入 zip 文件
                    zip_path = os.path.join(Constants.PathConstants.BinPath, "vscode-eslint.zip")
                    async with aiofiles.open(zip_path, 'wb') as f:
                        await f.write(response.content)
            except Exception as e:
                logger.error(f"failed to download vscode-eslint: {e}")
                return None

            # 解压
            try:
                await Archive.extract_zip(zip_path, Constants.PathConstants.BinPath)
                logger.info("extracted vscode-eslint archive")
            except Exception as e:
                logger.error(f"failed to extract vscode-eslint archive: {e}")
                return None

            # 删除 zip 文件
            try:
                await asyncio.to_thread(os.remove, zip_path)
            except Exception as e:
                logger.warning(f"failed to remove zip file: {e}")

            # 重命名解压后的目录
            extracted_path = os.path.join(Constants.PathConstants.BinPath, "vscode-eslint-main")
            final_path = os.path.join(Constants.PathConstants.BinPath, "vscode-eslint")

            # 如果目标目录已存在，先删除
            if await asyncio.to_thread(os.path.exists, final_path):
                logger.info(f"removing old eslint installation: {final_path}")
                await asyncio.to_thread(shutil.rmtree, final_path,False, None)  # type: ignore

            await asyncio.to_thread(os.rename, extracted_path, final_path)

            # 运行 npm install 和 npm run compile
            npm_cmd = "npm.cmd" if platform.system() == "Windows" else "npm"

            logger.info("running npm install...")
            proc = await asyncio.create_subprocess_exec(
                npm_cmd, "install",
                cwd=final_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            await proc.wait()

            if proc.returncode != 0:
                logger.error("failed to run npm install")
                return None

            logger.info("running npm run compile...")
            proc = await asyncio.create_subprocess_exec(
                npm_cmd, "run", "compile",
                cwd=final_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            await proc.wait()

            if proc.returncode != 0:
                logger.error("failed to run npm run compile")
                return None

            logger.info(f"installed VS Code ESLint server: {server_path}")

        # 4. 启动 ESLint 服务器
        bun_binary = await asyncio.to_thread(shutil.which, "bun")
        if not bun_binary:
            logger.error("bun not found, cannot run eslint server")
            return None

        logger.info(f"spawning eslint server: {bun_binary} {server_path} --stdio")

        process = await asyncio.create_subprocess_exec(
            bun_binary, server_path, "--stdio",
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


# 导出 ESLint 服务器实例
ESLint: LSPServerInfo = ESLintServer()

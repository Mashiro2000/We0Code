"""
JDTLS LSP 服务器实现
"""
import asyncio
import os
import platform
import re
import shutil
import tempfile
from typing import Optional

from loguru import logger

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.lsp.protocol import LSPServerInfo, Handle
from we0_agent.core.lsp.utils.helper import nearest_root, path_exists


class JDTLSServer:
    """
    JDTLS LSP 服务器
    """

    @property
    def id(self) -> str:
        """LSP 服务器 ID"""
        return "jdtls"

    @property
    def extensions(self) -> list[str]:
        """支持的文件扩展名"""
        return [".java"]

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
            "pom.xml",
            "build.gradle",
            "build.gradle.kts",
            ".project",
            ".classpath"
        ])

    async def spawn(self, root: str) -> Optional[Handle]:
        """
        启动 JDTLS LSP 服务器

        Args:
            root: 项目根目录

        Returns:
            Handle 或 None（如果无法启动）
        """

        # 1. 检查 Java 是否存在
        java_binary = await asyncio.to_thread(shutil.which, "java")
        if not isinstance(java_binary, str) or not java_binary:
            logger.error("Java 21 or newer is required to run the JDTLS. Please install it first.")
            return None

        # 2. 检查 Java 版本
        java_version = await self._get_java_version(java_binary)
        if java_version is None or java_version < 21:
            logger.error(f"JDTLS requires at least Java 21. Found: {java_version}")
            return None

        logger.info(f"found Java version {java_version}")

        # 3. 检查 JDTLS 是否已安装
        dist_path = os.path.join(Constants.PathConstants.bin_path, "jdtls")
        launcher_dir = os.path.join(dist_path, "plugins")

        installed = await path_exists(launcher_dir)

        # 4. 如果未安装，下载并安装
        if not installed:
            if SettingsStore.current().lsp_disable_download:
                logger.info("JDTLS not found and download is disabled")
                return None

            logger.info("downloading JDTLS LSP server")

            # 创建目录
            await asyncio.to_thread(os.makedirs, dist_path, exist_ok=True)

            # 下载 JDTLS
            release_url = "https://www.eclipse.org/downloads/download.php?file=/jdtls/snapshots/jdt-language-server-latest.tar.gz"
            archive_name = "release.tar.gz"
            archive_path = os.path.join(dist_path, archive_name)

            logger.info(f"downloading JDTLS archive from {release_url}")

            # 使用 curl 下载
            curl_proc = await asyncio.create_subprocess_exec(
                "curl", "-L", "-o", archive_name, release_url,
                cwd=dist_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            await curl_proc.wait()

            if curl_proc.returncode != 0:
                logger.error(f"failed to download JDTLS: exit code {curl_proc.returncode}")
                return None

            logger.info("extracting JDTLS archive")

            # 使用 tar 解压
            tar_proc = await asyncio.create_subprocess_exec(
                "tar", "-xzf", archive_name,
                cwd=dist_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            await tar_proc.wait()

            if tar_proc.returncode != 0:
                logger.error(f"failed to extract JDTLS: exit code {tar_proc.returncode}")
                return None

            # 删除 tar.gz 文件
            try:
                await asyncio.to_thread(os.remove, archive_path)
            except Exception as e:
                logger.warning(f"failed to remove archive file: {e}")

            logger.info("JDTLS download and extraction completed")

        # 5. 查找 launcher JAR 文件
        jar_file_name = await self._find_launcher_jar(launcher_dir)
        if not jar_file_name:
            logger.error(f"failed to locate the JDTLS launcher module in {dist_path}")
            return None

        launcher_jar = os.path.join(launcher_dir, jar_file_name)

        if not await path_exists(launcher_jar):
            logger.error(f"launcher JAR not found: {launcher_jar}")
            return None

        # 6. 确定配置目录
        config_dir = self._get_config_dir(dist_path)

        # 7. 创建临时数据目录
        data_dir = await asyncio.to_thread(
            tempfile.mkdtemp,
            prefix="we0-jdtls-data-"
        )

        logger.info(f"JDTLS data directory: {data_dir}")

        # 8. 启动 JDTLS 服务器
        args = [
            os.fsdecode(value)
            for value in [
                "-jar",
                launcher_jar,
                "-configuration",
                config_dir,
                "-data",
                data_dir,
                "-Declipse.application=org.eclipse.jdt.ls.core.id1",
                "-Dosgi.bundles.defaultStartLevel=4",
                "-Declipse.product=org.eclipse.jdt.ls.core.product",
                "-Dlog.level=ALL",
                "--add-modules=ALL-SYSTEM",
                "--add-opens", "java.base/java.util=ALL-UNNAMED",
                "--add-opens", "java.base/java.lang=ALL-UNNAMED",
            ]
        ]

        logger.info(f"spawning JDTLS: {java_binary} {' '.join(args[:4])}...")

        process = await asyncio.create_subprocess_exec(
            java_binary, *args,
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
    async def _get_java_version(java_binary: str) -> Optional[int]:
        r"""
        获取 Java 主版本号

        Args:
            java_binary: Java 可执行文件路径

        Returns:
            Java 主版本号，如果解析失败返回 None
        """
        try:
            proc = await asyncio.create_subprocess_exec(
                java_binary, "-version",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            _, stderr = await proc.communicate()

            # Java -version 输出在 stderr 中
            version_output = stderr.decode('utf-8', errors='ignore')

            # 匹配版本号格式：
            # - Java 8: "1.8.0_xxx"
            # - Java 9+: "21.0.1"
            match = re.search(r'"(\d+)\.(\d+)\.(\d+)', version_output)
            if match:
                major = int(match.group(1))
                # 如果是 1.x.x 格式（Java 8 及以下），主版本是第二个数字
                if major == 1:
                    return int(match.group(2))
                # 否则主版本是第一个数字
                return major

            return None
        except Exception as e:
            logger.error(f"failed to get Java version: {e}")
            return None

    @staticmethod
    async def _find_launcher_jar(launcher_dir: str) -> Optional[str]:
        """
        查找 launcher JAR 文件

        Args:
            launcher_dir: plugins 目录路径

        Returns:
            JAR 文件名，如果找不到返回 None
        """
        try:
            # 使用 shell 来处理通配符
            proc = await asyncio.create_subprocess_shell(
                "ls org.eclipse.equinox.launcher_*.jar",
                cwd=launcher_dir,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            stdout, _ = await proc.communicate()

            if proc.returncode == 0:
                jar_name = stdout.decode('utf-8').strip()
                # ls 可能返回多行，取第一行
                if jar_name:
                    return jar_name.split('\n')[0]

            return None
        except Exception as e:
            logger.error(f"failed to find launcher JAR: {e}")
            return None

    @staticmethod
    def _get_config_dir(dist_path: str) -> str:
        """
        根据平台确定配置目录

        Args:
            dist_path: JDTLS 安装目录

        Returns:
            配置目录路径
        """
        system = platform.system()
        if system == "Darwin":
            config_name = "config_mac"
        elif system == "Windows":
            config_name = "config_win"
        else:  # Linux 和其他
            config_name = "config_linux"

        return os.path.join(dist_path, config_name)


# 导出 JDTLS 服务器实例
JDTLS: LSPServerInfo = JDTLSServer()

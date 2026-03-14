import asyncio
import platform
from pathlib import Path


class Archive:
    """压缩包处理类"""

    @staticmethod
    async def extract_zip(zip_path: str, dest_dir: str) -> None:
        """
        解压 ZIP 文件

        Args:
            zip_path: ZIP 文件路径
            dest_dir: 目标解压目录
        """
        if platform.system() == "Windows":
            win_zip_path = Path(zip_path).resolve().as_posix()
            win_dest_dir = Path(dest_dir).resolve().as_posix()
            # $global:ProgressPreference 用于抑制 PowerShell 的蓝色进度条弹出
            cmd = f"$global:ProgressPreference = 'SilentlyContinue'; Expand-Archive -Path '{win_zip_path}' -DestinationPath '{win_dest_dir}' -Force"

            process = await asyncio.create_subprocess_exec(
                "powershell", "-NoProfile", "-NonInteractive", "-Command", cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL
            )
            await process.wait()
        else:
            process = await asyncio.create_subprocess_exec(
                "unzip", "-o", "-q", zip_path, "-d", dest_dir,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL
            )
            await process.wait()

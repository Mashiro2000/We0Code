"""
后台 Shell 管理器
负责创建、追踪和管理后台运行的 shell 进程
"""
import asyncio
import time
import uuid
from pathlib import Path
from typing import Awaitable, Callable, Optional, Dict, List, Literal

import aiofiles
import psutil
from loguru import logger
from pydantic import BaseModel, Field, PrivateAttr, ConfigDict

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore


class CreateShellResult(BaseModel):
    """创建 Shell 的返回结果"""
    success: bool
    shell_id: Optional[str] = None
    output_file: Optional[str] = None
    error: Optional[str] = None


class KillShellResult(BaseModel):
    """终止 Shell 的返回结果"""
    success: bool
    message: str


class ShellInfo(BaseModel):
    """Shell 信息"""
    id: str
    command: str
    status: Literal["running", "completed", "failed", "killed"]
    duration: float
    exit_code: Optional[int]
    output_file: str
    description: Optional[str] = None


class ShellStats(BaseModel):
    """Shell 统计信息"""
    total: int
    running: int
    completed: int
    failed: int
    killed: int
    max_shells: int
    available: int


class BackgroundShell(BaseModel):
    """后台 Shell 任务"""

    id: str
    command: str
    cwd: str
    output_file: str
    description: Optional[str] = None
    env: Dict[str, str] = Field(default_factory=dict)
    status: Literal["running", "completed", "failed", "killed"] = "running"
    start_time: float = Field(default_factory=time.time)
    end_time: Optional[float] = None
    exit_code: Optional[int] = None

    # 这些字段不序列化
    process: Optional[asyncio.subprocess.Process] = Field(default=None, exclude=True)
    _output_task: Optional[asyncio.Task] = PrivateAttr(default=None)
    _on_complete: Optional[Callable[["BackgroundShell"], Awaitable[None]]] = PrivateAttr(default=None)

    model_config = ConfigDict(arbitrary_types_allowed=True)

    def get_output_task(self) -> Optional[asyncio.Task]:
        return self._output_task

    def set_output_task(self, task: asyncio.Task):
        self._output_task = task

    def get_on_complete(self) -> Optional[Callable[["BackgroundShell"], Awaitable[None]]]:
        return self._on_complete

    def set_on_complete(self, cb: Callable[["BackgroundShell"], Awaitable[None]]) -> None:
        self._on_complete = cb

    def get_duration(self) -> float:
        """获取运行时长（秒）"""
        end = self.end_time or time.time()
        return end - self.start_time

    def is_running(self) -> bool:
        """是否还在运行"""
        return self.status == "running"


class ShellManager:
    """Shell 管理器"""

    def __init__(
            self,
            max_shells: int = 10,
            max_output_size: int = 10 * 1024 * 1024,  # 10MB
            session_id: str = "shell"
    ):
        self.max_shells = max_shells
        self.max_output_size = max_output_size
        self.session_id = session_id
        self._shells: Dict[str, BackgroundShell] = {}
        self._semaphore = asyncio.Semaphore(max_shells)  # 并发控制
        task_dir = Path(Constants.PathConstants.OptPutPath)
        self.output_dir = task_dir / session_id
        self.output_dir.mkdir(parents=True, exist_ok=True)

    async def create_shell(
            self,
            command: str,
            cwd: str,
            env: Optional[Dict[str, str]] = None,
            description: Optional[str] = None,
            on_complete: Optional[Callable[["BackgroundShell"], Awaitable[None]]] = None,
    ) -> CreateShellResult:
        """创建后台 shell"""
        # 检查是否已满（不阻塞等待，立即返回错误）
        if self._semaphore.locked():
            running_count = len([s for s in self._shells.values() if s.is_running()])
            return CreateShellResult(
                success=False,
                shell_id=None,
                error=f"Maximum concurrent shells reached ({running_count}/{self.max_shells}). Please wait for running tasks to complete."
            )

        # 获取信号量
        await self._semaphore.acquire()

        try:
            # 生成 shell ID
            shell_id = self._generate_shell_id()

            # 构造输出文件路径: ~/.we0claw/output/{session_id}/{shell_id}.output
            output_file = str(self.output_dir / f"{shell_id}.output")

            # 创建 shell 对象
            shell = BackgroundShell(
                id=shell_id,
                command=command,
                cwd=cwd or SettingsStore.current().workdir,
                output_file=output_file,
                env=dict(env or {}),
                description=description,
            )
            self._shells[shell_id] = shell

            # 挂载完成回调
            if on_complete:
                shell._on_complete = on_complete

            # 启动后台任务（任务完成后会释放信号量）
            shell._output_task = asyncio.create_task(
                self._run_shell_with_release(shell)
            )

            logger.info(f"Created background shell {shell_id}: {command[:50]}...")

            return CreateShellResult(
                success=True,
                shell_id=shell_id,
                output_file=output_file,
                error=None
            )

        except Exception as e:
            # 创建失败，立即释放信号量
            self._semaphore.release()
            logger.error(f"Failed to create shell: {e}")
            return CreateShellResult(
                success=False,
                shell_id=None,
                error=str(e)
            )

    async def _run_shell_with_release(self, shell: BackgroundShell):
        """执行 shell 并在完成后释放信号量 + 触发回调"""
        try:
            await self._run_shell(shell)
        finally:
            self._semaphore.release()

            # 触发完成回调 (与 agent_manager 对称)
            if shell._on_complete:
                try:
                    await shell._on_complete(shell)
                except Exception as cb_err:
                    logger.error(f"Shell {shell.id} on_complete callback error: {cb_err}")

    async def _run_shell(self, shell: BackgroundShell):
        """执行 shell 命令并流式写入输出文件"""
        try:
            # 打开输出文件（覆盖模式）
            async with aiofiles.open(shell.output_file, 'w', encoding='utf-8') as f:
                # 启动进程
                shell.process = await asyncio.create_subprocess_shell(
                    shell.command,
                    cwd=shell.cwd,
                    env=shell.env or None,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,  # 合并 stderr 到 stdout
                    shell=True
                )

                logger.debug(f"Shell {shell.id} process started (PID: {shell.process.pid})")

                # 流式读取输出并写入文件
                total_size = 0
                limit_reached = False
                stdout = shell.process.stdout
                if stdout is None:
                    raise RuntimeError("Shell stdout pipe is not available")

                async for line in stdout:
                    text = line.decode('utf-8', errors='replace')
                    total_size += len(text)

                    # 检查输出大小限制
                    if total_size <= self.max_output_size:
                        await f.write(text)
                        await f.flush()  # 立即刷新到磁盘
                    elif not limit_reached:
                        # 第一次超过限制时写入提示
                        await f.write("\n[Output limit reached - further output discarded]\n")
                        await f.flush()
                        limit_reached = True

                # 等待进程结束
                await shell.process.wait()
                shell.exit_code = shell.process.returncode
                shell.status = "completed" if shell.exit_code == 0 else "failed"

                logger.info(f"Shell {shell.id} completed with exit code {shell.exit_code}")

        except asyncio.CancelledError:
            # 任务被取消（用户主动 kill）
            shell.status = "killed"
            if shell.process:
                await self.kill_process_tree(shell.process.pid, shell.id)

            logger.info(f"Shell {shell.id} was cancelled")
            raise  # 重新抛出 CancelledError

        except Exception as e:
            # 执行出错
            shell.status = "failed"
            shell.exit_code = -1
            logger.error(f"Shell {shell.id} failed with error: {e}")

            # 写入错误信息到文件
            try:
                async with aiofiles.open(shell.output_file, 'a', encoding='utf-8') as f:
                    await f.write(f"\n[Error: {str(e)}]\n")
            except Exception as e:
                logger.error(f"{type(e).__name__}: {str(e)}")

        finally:
            shell.end_time = time.time()

    def get_shell(self, shell_id: str) -> Optional[BackgroundShell]:
        """获取 shell 对象"""
        return self._shells.get(shell_id)

    async def get_output(self, shell_id: str) -> Optional[str]:
        """读取 shell 的输出文件（直接通过 shell_id 构造路径）"""
        # 根据 shell_id 构造输出文件路径
        output_file = self.output_dir / f"{shell_id}.output"

        try:
            async with aiofiles.open(output_file, 'r', encoding='utf-8') as f:
                return await f.read()
        except FileNotFoundError:
            return "(no output yet)"
        except Exception as e:
            logger.error(f"Failed to read output for shell {shell_id}: {e}")
            return f"(error reading output: {e})"

    @staticmethod
    async def kill_process_tree(pid: int, shell_id: str):
        """终止进程树（包括所有子进程）"""
        try:
            parent = psutil.Process(pid)
            children = parent.children(recursive=True)

            # 先终止所有子进程
            for child in children:
                try:
                    child.terminate()
                except psutil.NoSuchProcess:
                    pass

            # 终止父进程
            parent.terminate()

            # 等待 2 秒让进程优雅退出
            gone, alive = psutil.wait_procs([parent] + children, timeout=2.0)

            # 强制 kill 还活着的进程
            for proc in alive:
                try:
                    proc.kill()
                except psutil.NoSuchProcess:
                    pass

            logger.info(f"Shell {shell_id} process tree killed (parent PID: {pid}, {len(children)} children)")

        except psutil.NoSuchProcess:
            logger.debug(f"Process {pid} for shell {shell_id} already gone")
        except Exception as e:
            logger.warning(f"Failed to kill process tree for shell {shell_id}: {e}")

    async def kill_shell(self, shell_id: str) -> KillShellResult:
        """终止 shell（包括所有子进程）"""
        shell = self._shells.get(shell_id)
        if not shell:
            return KillShellResult(
                success=False,
                message=f"Shell {shell_id} not found"
            )

        if not shell.is_running():
            return KillShellResult(
                success=False,
                message=f"Shell {shell_id} is already {shell.status}"
            )

        # 取消输出收集任务
        if out_put_task := shell.get_output_task():
            out_put_task.cancel()

        # 终止进程树
        if shell.process:
            try:
                await self.kill_process_tree(shell.process.pid, shell_id)
                # 等待 asyncio process 对象完成
                try:
                    await asyncio.wait_for(shell.process.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    logger.warning(f"Shell {shell_id} timed out")
            except Exception as e:
                logger.error(f"Failed to kill shell {shell_id}: {e}")
                return KillShellResult(
                    success=False,
                    message=f"Failed to kill shell: {e}"
                )

        shell.status = "killed"
        shell.end_time = time.time()

        return KillShellResult(
            success=True,
            message=f"Shell {shell_id} terminated"
        )

    def list_shells(self) -> List[ShellInfo]:
        """列出所有 shell"""
        return [
            ShellInfo(
                id=shell.id,
                command=shell.command,
                status=shell.status,
                duration=shell.get_duration(),
                exit_code=shell.exit_code,
                output_file=shell.output_file,
                description=shell.description,
            )
            for shell in self._shells.values()
        ]

    def cleanup_finished(self) -> int:
        """清理已完成的 shell（从内存中移除，不删除输出文件）"""
        to_remove = [
            shell_id for shell_id, shell in self._shells.items()
            if not shell.is_running()
        ]
        for shell_id in to_remove:
            del self._shells[shell_id]

        if to_remove:
            logger.debug(f"Cleaned up {len(to_remove)} finished shells")

        return len(to_remove)

    def get_stats(self) -> ShellStats:
        """获取统计信息"""
        stats = {"running": 0, "completed": 0, "failed": 0, "killed": 0}

        # 一次遍历统计所有状态
        for shell in self._shells.values():
            if shell.status in stats:
                stats[shell.status] += 1

        return ShellStats(
            total=len(self._shells),
            running=stats["running"],
            completed=stats["completed"],
            failed=stats["failed"],
            killed=stats["killed"],
            max_shells=self.max_shells,
            available=self.max_shells - stats["running"],
        )

    @staticmethod
    def _generate_shell_id() -> str:
        """生成唯一的 shell ID"""
        return f"bash_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"


shell_manager = ShellManager()


def get_shell_manager() -> ShellManager:
    return shell_manager

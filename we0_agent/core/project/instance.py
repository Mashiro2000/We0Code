import asyncio
import inspect
import os
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import AsyncIterator, Dict, TypeVar, cast, overload

from loguru import logger
from pydantic import BaseModel, ConfigDict

from we0_agent.core.project.project import Project, ProjectInfo
from we0_agent.core.project.state import Dispose, State


class InstanceContext(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    directory: str
    worktree: str
    project: ProjectInfo


_context: ContextVar[InstanceContext] = ContextVar("instance")
_cache: Dict[str, asyncio.Task[InstanceContext]] = {}

_disposing_all: list[asyncio.Task[None] | None] = [None]
R = TypeVar("R")


@asynccontextmanager
async def _provide_context(ctx: InstanceContext) -> AsyncIterator[None]:
    token = _context.set(ctx)
    try:
        yield
    finally:
        _context.reset(token)


class Instance:

    @staticmethod
    @overload
    async def provide(
            directory: str,
            fn: Callable[[], Awaitable[R]],
            init: Callable[[], Awaitable[None]] | None = None,
    ) -> R:
        ...

    @staticmethod
    @overload
    async def provide(
            directory: str,
            fn: Callable[[], R],
            init: Callable[[], Awaitable[None]] | None = None,
    ) -> R:
        ...

    @staticmethod
    async def provide(
            directory: str,
            fn: Callable[[], R | Awaitable[R]],
            init: Callable[[], Awaitable[None]] | None = None,
    ) -> R:
        directory = os.path.abspath(directory)
        if directory not in _cache:
            async def _build() -> InstanceContext:
                from we0_agent.common.settings.settings import SettingsStore

                result = await Project.from_directory(directory)
                await SettingsStore.preload(directory, project_root=result.sandbox)
                _ctx = InstanceContext(
                    directory=directory,
                    worktree=result.sandbox,
                    project=result.project,
                )
                async with _provide_context(_ctx):
                    if init:
                        await init()
                return _ctx

            _cache[directory] = asyncio.create_task(_build())

        ctx = await _cache[directory]
        async with _provide_context(ctx):
            f = fn()
            if inspect.isawaitable(f):
                return await cast(Awaitable[R], f)
            return f

    @staticmethod
    def state[S](init: Callable[[], S], dispose: Dispose[S] | None = None) -> Callable[[], S]:
        return State.create(lambda: Instance.directory(), init, dispose)

    @staticmethod
    def directory() -> str:
        return _context.get().directory

    @staticmethod
    def set_directory(new_directory: str) -> None:
        """切换当前 Instance 的工作目录（用于 EnterWorktree）。
        直接修改 ContextVar 里的 InstanceContext 对象，
        同一 asyncio Task 后续所有 Instance.directory() 都返回新路径。
        """
        _context.get().directory = new_directory

    @staticmethod
    def worktree() -> str:
        return _context.get().worktree

    @staticmethod
    def project() -> ProjectInfo:
        return _context.get().project

    @staticmethod
    def display_path(filepath: str) -> str:
        """
        生成用于显示的路径:
        - 在项目内(worktree) → 相对路径 (如 src/foo.py)
        - 在项目外 → 绝对路径 (如 /private/tmp/test.txt)
        """
        worktree = Instance.worktree()
        abs_filepath = os.path.abspath(filepath)
        abs_worktree = os.path.abspath(worktree)

        # 判断文件是否在 worktree 内
        try:
            common = os.path.commonpath([abs_filepath, abs_worktree])
            # 如果共同祖先就是 worktree,说明文件在项目内
            if common == abs_worktree:
                return os.path.relpath(abs_filepath, abs_worktree)
        except ValueError:
            # 不同驱动器(Windows),无共同路径
            pass

        # 项目外 → 绝对路径
        return abs_filepath

    @staticmethod
    async def dispose() -> None:
        directory = Instance.directory()
        logger.info(f"disposing instance, directory={directory}")
        await State.dispose(directory)
        _cache.pop(directory)

    @staticmethod
    async def dispose_all() -> None:
        existing = _disposing_all[0]
        if existing is not None:
            return await existing

        async def _run() -> None:
            logger.info("disposing all instances")
            entries = list(_cache.items())
            for directory, task in entries:
                if _cache.get(directory) is not task:
                    continue

                try:
                    ctx = await task
                except Exception as e:
                    logger.warning(f"instance dispose failed, directory={directory}, error={e}")
                    if _cache.get(directory) is task:
                        _cache.pop(directory)
                    continue

                if _cache.get(directory) is not task:
                    continue

                async with _provide_context(ctx):
                    await Instance.dispose()

        running = asyncio.create_task(_run())
        _disposing_all[0] = running
        try:
            await running
        finally:
            _disposing_all[0] = None

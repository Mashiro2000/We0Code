import asyncio
import hashlib
import os
import shutil
import threading
from collections.abc import Coroutine
from pathlib import Path
from typing import ClassVar, Optional, TypeVar

from loguru import logger
from pydantic import BaseModel

from we0_agent.core.utils.filesystem import Filesystem
from we0_agent.core.utils.git import git


class ProjectInfo(BaseModel):
    id: str
    worktree: str
    vcs: Optional[str] = None


class DirectoryResult(BaseModel):
    project: ProjectInfo
    sandbox: str


_T = TypeVar("_T")


class Project:
    _sync_directory_cache: ClassVar[dict[str, DirectoryResult]] = {}
    _sync_root_cache: ClassVar[dict[tuple[str, tuple[str, ...]], str]] = {}
    _sync_cache_lock: ClassVar[threading.Lock] = threading.Lock()

    @classmethod
    def from_directory_sync(cls, directory: str) -> DirectoryResult:
        normalized = os.path.abspath(directory)
        with cls._sync_cache_lock:
            cached = cls._sync_directory_cache.get(normalized)
        if cached is not None:
            return cached
        result = cls._run_coroutine_sync(cls.from_directory(normalized))
        with cls._sync_cache_lock:
            cls._sync_directory_cache[normalized] = result
        return result

    @classmethod
    def resolve_root_sync(
            cls,
            directory: str | os.PathLike[str],
            *,
            fallback_markers: tuple[str, ...] = (),
    ) -> str:
        start = Path(directory).expanduser().resolve()
        cache_key = (start.as_posix(), fallback_markers)
        with cls._sync_cache_lock:
            cached_root = cls._sync_root_cache.get(cache_key)
        if cached_root is not None:
            return cached_root
        resolved_root: Path | None = None

        try:
            result = cls.from_directory_sync(start.as_posix())
        except Exception as e:
            logger.debug(f"{type(e).__name__}: {e}")
        else:
            sandbox = Path(result.sandbox).expanduser().resolve()
            if sandbox != start or result.project.vcs == "git":
                resolved_root = sandbox

        fallback_root: Path | None = None
        for candidate in (start, *start.parents):
            if fallback_root is None and any((candidate / marker).exists() for marker in fallback_markers):
                fallback_root = candidate

        resolved = str(resolved_root or fallback_root or start)
        with cls._sync_cache_lock:
            cls._sync_root_cache[cache_key] = resolved
        return resolved

    @staticmethod
    def _run_coroutine_sync(coro: Coroutine[object, object, _T]) -> _T:
        loop_holder: dict[str, asyncio.AbstractEventLoop] = {}
        ready = threading.Event()

        def _run_loop() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            loop_holder["loop"] = loop
            ready.set()
            try:
                loop.run_forever()
            finally:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.run_until_complete(loop.shutdown_asyncgens())
                loop.run_until_complete(loop.shutdown_default_executor())
                loop.close()

        thread = threading.Thread(target=_run_loop, name="we0-project-sync", daemon=True)
        thread.start()
        ready.wait()
        loop = loop_holder["loop"]
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            return future.result()
        finally:
            loop.call_soon_threadsafe(loop.stop)
            thread.join(timeout=2)

    @staticmethod
    def directory_id(directory: str) -> str:
        normalized = os.path.abspath(directory)
        digest = hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:16]
        return f"dir-{digest}"

    @staticmethod
    def git_path(cwd: str, name: str) -> str:
        name = name.rstrip("\r\n")
        if not name:
            return cwd
        name = Path(name).as_posix()
        if os.path.isabs(name):
            return os.path.normpath(name)
        return os.path.normpath(os.path.join(cwd, name))

    @classmethod
    async def from_directory(cls, directory: str) -> DirectoryResult:
        logger.debug(f"from_directory: {directory}")

        git_dir = None
        async for found in Filesystem.up([".git"], directory):
            git_dir = found
            break

        if not git_dir:
            return DirectoryResult(
                project=ProjectInfo(id=cls.directory_id(directory), worktree=directory),
                sandbox=directory,
            )

        sandbox = os.path.dirname(git_dir)
        git_binary = await asyncio.to_thread(shutil.which, "git")

        # 读取缓存 id（.git/we0 文件）
        id_file = Path(git_dir) / "we0"
        project_id: str | None = None
        try:
            project_id = (await Filesystem.read_text(id_file)).strip() or None
        except Exception as e:
            logger.debug(f"{type(e).__name__}: {e}")

        if not git_binary:
            return DirectoryResult(
                project=ProjectInfo(id=project_id or cls.directory_id(sandbox), worktree=sandbox),
                sandbox=sandbox,
            )

        # 从 root commit 生成 id
        if not project_id:
            result = await git(["rev-list", "--max-parents=0", "--all"], cwd=sandbox)
            if result.exit_code == 0:
                roots = sorted(line.strip() for line in result.text().splitlines() if line.strip())
                project_id = roots[0] if roots else None
            else:
                return DirectoryResult(
                    project=ProjectInfo(id=cls.directory_id(sandbox), worktree=sandbox),
                    sandbox=sandbox,
                )
            if project_id:
                try:
                    await asyncio.to_thread(id_file.write_text, project_id)
                except Exception as e:
                    logger.warning(f"{type(e).__name__}: {e}")

        if not project_id:
            return DirectoryResult(
                project=ProjectInfo(id=cls.directory_id(sandbox), worktree=sandbox),
                sandbox=sandbox,
            )

        # 取 show-toplevel 作为 sandbox
        top_result = await git(["rev-parse", "--show-toplevel"], cwd=sandbox)
        if top_result.exit_code != 0:
            return DirectoryResult(
                project=ProjectInfo(id=project_id, worktree=sandbox),
                sandbox=sandbox,
            )
        sandbox = cls.git_path(sandbox, top_result.text())

        # 取 git-common-dir 作为真正的 worktree 根
        common_result = await git(["rev-parse", "--git-common-dir"], cwd=sandbox)
        if common_result.exit_code != 0:
            return DirectoryResult(
                project=ProjectInfo(id=project_id, worktree=sandbox, vcs="git"),
                sandbox=sandbox,
            )

        common = cls.git_path(sandbox, common_result.text())
        worktree = sandbox if common == sandbox else os.path.dirname(common)

        return DirectoryResult(
            project=ProjectInfo(id=project_id, worktree=worktree, vcs="git"),
            sandbox=sandbox,
        )

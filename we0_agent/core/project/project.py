import asyncio
import hashlib
import os
import shutil
from pathlib import Path
from typing import ClassVar, Optional

from loguru import logger
from pydantic import BaseModel

from we0_agent.common.constants.constants import Constants
from we0_agent.core.utils.filesystem import Filesystem
from we0_agent.core.utils.git import git


class ProjectInfo(BaseModel):
    id: str
    worktree: str
    vcs: Optional[str] = None


class DirectoryResult(BaseModel):
    project: ProjectInfo
    sandbox: str


class Project:
    _directory_cache: ClassVar[dict[tuple[str, str, str], DirectoryResult]] = {}
    _pending_resolutions: ClassVar[dict[tuple[str, str, str], asyncio.Task[DirectoryResult]]] = {}

    @staticmethod
    def _global_we0claw_root() -> str:
        return Path(Constants.PathConstants.We0clawDir).expanduser().resolve().as_posix()

    @staticmethod
    def _profiles_root() -> str:
        return Path(Constants.PathConstants.ProfilesPath).expanduser().resolve().as_posix()

    @classmethod
    def _cache_key(cls, directory: str) -> tuple[str, str, str]:
        normalized = os.path.abspath(directory)
        return (
            normalized,
            cls._global_we0claw_root(),
            cls._profiles_root(),
        )

    @classmethod
    def clear_cache(cls) -> None:
        cls._directory_cache.clear()
        cls._pending_resolutions.clear()

    @staticmethod
    def _we0_profile_root(directory: str) -> str | None:
        profiles_root = Path(Project._profiles_root())
        target = Path(directory).expanduser().resolve()
        try:
            relative = target.relative_to(profiles_root)
        except ValueError:
            return None
        if not relative.parts:
            return None
        return (profiles_root / relative.parts[0]).as_posix()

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
        directory = os.path.abspath(directory)
        cache_key = cls._cache_key(directory)
        cached = cls._directory_cache.get(cache_key)
        if cached is not None:
            return cached.model_copy(deep=True)

        pending = cls._pending_resolutions.get(cache_key)
        if pending is None:
            logger.debug(f"from_directory: {directory}")
            pending = asyncio.create_task(cls._resolve_uncached(directory))
            cls._pending_resolutions[cache_key] = pending

        try:
            resolved = await pending
        except Exception:
            if cls._pending_resolutions.get(cache_key) is pending:
                cls._pending_resolutions.pop(cache_key, None)
            raise

        if cls._pending_resolutions.get(cache_key) is pending:
            cls._pending_resolutions.pop(cache_key, None)
        cls._directory_cache[cache_key] = resolved.model_copy(deep=True)
        return resolved.model_copy(deep=True)

    @classmethod
    async def _resolve_uncached(cls, directory: str) -> DirectoryResult:
        profile_root = cls._we0_profile_root(directory)
        if profile_root is not None:
            return DirectoryResult(
                project=ProjectInfo(id=cls.directory_id(profile_root), worktree=profile_root),
                sandbox=profile_root,
            )

        git_dir = None
        async for found in Filesystem.up([".git"], directory):
            git_dir = found
            break

        if not git_dir:
            project_config_dir = None
            async for found in Filesystem.up([".we0claw"], directory):
                if os.path.abspath(found) == cls._global_we0claw_root():
                    continue
                project_config_dir = found
                break
            if project_config_dir:
                sandbox = os.path.dirname(project_config_dir)
                return DirectoryResult(
                    project=ProjectInfo(id=cls.directory_id(sandbox), worktree=sandbox),
                    sandbox=sandbox,
                )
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

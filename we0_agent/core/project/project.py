import asyncio
import hashlib
import os
import shutil
from pathlib import Path
from typing import Optional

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


class Project:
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
        logger.debug(f"from_directory: {directory}")

        git_dir = None
        async for found in Filesystem.up([".git"], directory):
            git_dir = found
            break

        if not git_dir:
            project_config_dir = None
            async for found in Filesystem.up([".we0claw"], directory):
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

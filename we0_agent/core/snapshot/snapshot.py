"""Snapshot storage and versioning."""
from __future__ import annotations

import os
from typing import Literal
from typing import Optional

import aiofiles
import aiofiles.os
from loguru import logger
from pydantic import BaseModel

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.path_resolver.project_paths import ProjectPathResolver
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.message import FileDiff
from we0_agent.core.utils.git import git


# ---------------------------------------------------------------------------
# Patch
# ---------------------------------------------------------------------------

class Patch(BaseModel):
    hash: str
    files: list[str]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

_GIT_FLAGS = [
    "-c", "core.autocrlf=false",
    "-c", "core.longpaths=true",
    "-c", "core.symlinks=true",
]

_GIT_FLAGS_QUOTEPATH = _GIT_FLAGS + ["-c", "core.quotepath=false"]


def get_gitdir() -> str:
    """Get snapshot git directory path."""
    return ProjectPathResolver.current(Constants.PathConstants.We0clawDir).snapshot_dir.as_posix()


async def sync_exclude(gitdir: str) -> None:
    """Sync .git/info/exclude from main repo to snapshot repo."""
    exclude_dir = os.path.join(gitdir, "info")
    await aiofiles.os.makedirs(exclude_dir, exist_ok=True)
    target = os.path.join(exclude_dir, "exclude")

    # 找主 repo 的 exclude 文件路径
    result = await git(
        ["rev-parse", "--path-format=absolute", "--git-path", "info/exclude"],
        cwd=Instance.worktree(),
    )
    source = result.text().strip() if result.exit_code == 0 and result.text().strip() else None

    if not source or not await aiofiles.os.path.exists(source):
        async with aiofiles.open(target, "w") as f:
            await f.write("")
        return

    async with aiofiles.open(source, "r") as f:
        text = await f.read()
    async with aiofiles.open(target, "w") as f:
        await f.write(text)


async def add(gitdir: str) -> None:
    """Sync exclude and run git add."""
    await sync_exclude(gitdir)
    await git(
        _GIT_FLAGS + ["--git-dir", gitdir, "--work-tree", Instance.worktree(), "add", "."],
        cwd=Instance.directory(),
    )


# ---------------------------------------------------------------------------
# Snapshot namespace
# ---------------------------------------------------------------------------

class Snapshot:

    @staticmethod
    async def init() -> None:
        """Initialize snapshot system.

        TODO: Register periodic cleanup task once Scheduler module is ready.
        """
        pass

    @staticmethod
    async def cleanup() -> None:
        """Run git gc --prune=7.days on snapshot repo."""
        if Instance.project().vcs != "git":
            return
        if not SettingsStore.current().code.runtime.snapshot:
            return

        gitdir = get_gitdir()
        if not await aiofiles.os.path.exists(gitdir):
            return

        result = await git(
            ["--git-dir", gitdir, "--work-tree", Instance.worktree(), "gc", "--prune=7.days"],
            cwd=Instance.directory(),
        )
        if result.exit_code != 0:
            logger.warning(
                f"snapshot cleanup failed exitCode={result.exit_code} "
                f"stderr={result.stderr.decode()}"
            )
            return
        logger.info("snapshot cleanup done prune=7.days")

    @staticmethod
    async def track() -> Optional[str]:
        """Track current state and return tree hash."""
        if Instance.project().vcs != "git":
            return None
        if not SettingsStore.current().code.runtime.snapshot:
            return None

        gitdir = get_gitdir()
        directory = Instance.directory()
        worktree = Instance.worktree()

        just_created = not await aiofiles.os.path.exists(gitdir)
        if just_created:
            await aiofiles.os.makedirs(gitdir, exist_ok=True)
            await git(["init"], cwd=directory, env={**os.environ, "GIT_DIR": gitdir, "GIT_WORK_TREE": worktree})
            for key, val in [
                ("core.autocrlf", "false"),
                ("core.longpaths", "true"),
                ("core.symlinks", "true"),
                ("core.fsmonitor", "false"),
            ]:
                await git(["--git-dir", gitdir, "config", key, val], cwd=directory)
            logger.info("snapshot initialized")

        await add(gitdir)

        result = await git(
            ["--git-dir", gitdir, "--work-tree", worktree, "write-tree"],
            cwd=directory,
        )
        hash_ = result.text().strip()
        logger.info(f"snapshot tracking hash={hash_} cwd={directory}")
        return hash_

    @staticmethod
    async def patch(hash: str) -> Patch:
        """Return list of modified files since hash."""
        gitdir = get_gitdir()
        directory = Instance.directory()
        worktree = Instance.worktree()

        await add(gitdir)

        result = await git(
            _GIT_FLAGS_QUOTEPATH + [
                "--git-dir", gitdir, "--work-tree", worktree,
                "diff", "--no-ext-diff", "--name-only", hash, "--", ".",
            ],
            cwd=directory,
        )

        if result.exit_code != 0:
            logger.warning(f"snapshot patch failed hash={hash} exitCode={result.exit_code}")
            return Patch(hash=hash, files=[])

        files = [
            os.path.normpath(os.path.join(worktree, f.strip())).replace("\\", "/")
            for f in result.text().strip().splitlines()
            if f.strip()
        ]
        return Patch(hash=hash, files=files)

    @staticmethod
    async def restore(snapshot: str) -> None:
        """Restore worktree to specified snapshot using git read-tree and checkout-index."""
        logger.info(f"snapshot restore commit={snapshot}")
        gitdir = get_gitdir()
        worktree = Instance.worktree()

        result = await git(
            _GIT_FLAGS + ["--git-dir", gitdir, "--work-tree", worktree, "read-tree", snapshot],
            cwd=worktree,
        )
        if result.exit_code != 0:
            logger.error(
                f"snapshot restore read-tree failed snapshot={snapshot} "
                f"exitCode={result.exit_code} stderr={result.stderr.decode()}"
            )
            return

        result2 = await git(
            _GIT_FLAGS + ["--git-dir", gitdir, "--work-tree", worktree, "checkout-index", "-a", "-f"],
            cwd=worktree,
        )
        if result2.exit_code != 0:
            logger.error(
                f"snapshot restore checkout-index failed snapshot={snapshot} "
                f"exitCode={result2.exit_code} stderr={result2.stderr.decode()}"
            )

    @staticmethod
    async def revert(patches: list[Patch]) -> None:
        """Revert files to specified snapshot versions."""
        seen: set[str] = set()
        gitdir = get_gitdir()
        worktree = Instance.worktree()

        for item in patches:
            for file in item.files:
                if file in seen:
                    continue
                logger.info(f"snapshot reverting file={file} hash={item.hash}")

                result = await git(
                    _GIT_FLAGS + ["--git-dir", gitdir, "--work-tree", worktree,
                                  "checkout", item.hash, "--", file],
                    cwd=worktree,
                )

                if result.exit_code != 0:
                    rel = os.path.relpath(file, worktree)
                    check = await git(
                        _GIT_FLAGS + ["--git-dir", gitdir, "--work-tree", worktree,
                                      "ls-tree", item.hash, "--", rel],
                        cwd=worktree,
                    )
                    if check.exit_code == 0 and check.text().strip():
                        logger.info(f"snapshot file existed but checkout failed, keeping file={file}")
                    else:
                        logger.info(f"snapshot file not in snapshot, deleting file={file}")
                        try:
                            await aiofiles.os.remove(file)
                        except FileNotFoundError:
                            pass

                seen.add(file)

    @staticmethod
    async def diff_full(from_hash: str, to_hash: str) -> list["FileDiff"]:
        """Return full diffs for all files between two snapshots."""
        gitdir = get_gitdir()
        directory = Instance.directory()
        worktree = Instance.worktree()

        result: list[FileDiff] = []
        status: dict[str, Literal["added", "deleted", "modified"]] = {}

        # 第一步：获取 name-status（文件变更类型）
        r_status = await git(
            _GIT_FLAGS_QUOTEPATH + [
                "--git-dir", gitdir, "--work-tree", worktree,
                "diff", "--no-ext-diff", "--name-status", "--no-renames",
                from_hash, to_hash, "--", ".",
            ],
            cwd=directory,
        )
        for line in r_status.text().strip().splitlines():
            if not line:
                continue
            parts = line.split("\t", 1)
            if len(parts) != 2:
                continue
            code, file = parts
            kind: Literal["added", "deleted", "modified"] = "added" if code.startswith(
                "A") else "deleted" if code.startswith("D") else "modified"
            status[file] = kind

        # 第二步：获取 numstat（增删行数 + 文件列表）
        r_numstat = await git(
            _GIT_FLAGS_QUOTEPATH + [
                "--git-dir", gitdir, "--work-tree", worktree,
                "diff", "--no-ext-diff", "--no-renames", "--numstat",
                from_hash, to_hash, "--", ".",
            ],
            cwd=directory,
        )
        for line in r_numstat.text().strip().splitlines():
            if not line:
                continue
            parts = line.split("\t", 2)
            if len(parts) != 3:
                continue
            additions_s, deletions_s, file = parts
            is_binary = additions_s == "-" and deletions_s == "-"

            if is_binary:
                before = ""
                after = ""
            else:
                r_before = await git(
                    _GIT_FLAGS + ["--git-dir", gitdir, "--work-tree", worktree,
                                  "show", f"{from_hash}:{file}"],
                    cwd=directory,
                )
                before = r_before.text() if r_before.exit_code == 0 else ""

                r_after = await git(
                    _GIT_FLAGS + ["--git-dir", gitdir, "--work-tree", worktree,
                                  "show", f"{to_hash}:{file}"],
                    cwd=directory,
                )
                after = r_after.text() if r_after.exit_code == 0 else ""

            try:
                added = 0 if is_binary else int(additions_s)
            except ValueError:
                added = 0
            try:
                deleted = 0 if is_binary else int(deletions_s)
            except ValueError:
                deleted = 0

            result.append(FileDiff(
                file=file,
                before=before,
                after=after,
                additions=added,
                deletions=deleted,
                status=status.get(file, "modified"),
            ))

        return result

    @staticmethod
    async def diff(hash: str) -> str:
        """Return full diff text since hash."""
        gitdir = get_gitdir()
        worktree = Instance.worktree()

        await add(gitdir)

        result = await git(
            _GIT_FLAGS_QUOTEPATH + [
                "--git-dir", gitdir, "--work-tree", worktree,
                "diff", "--no-ext-diff", hash, "--", ".",
            ],
            cwd=worktree,
        )

        if result.exit_code != 0:
            logger.warning(f"snapshot diff failed hash={hash} exitCode={result.exit_code}")
            return ""

        return result.text().strip()

"""
Skill 目录监听器 — 生产者/消费者模式

生产者：watchfiles 后台监听 skills 目录
  - 子目录增删
  - SKILL.md / skill.md 变更
  → 触发 skill_scanner.scan() → event.set()

消费者：prompt.py loop 每轮检查 event.is_set()
  → 取 skill_scanner.to_system_reminder() 注入 system prompt
  → event.clear()
"""
import asyncio
from pathlib import Path
from typing import Optional, Set

from loguru import logger
from watchfiles import awatch, Change

from we0_agent.common.constants.constants import Constants
from we0_agent.core.project.instance import Instance
from we0_agent.core.skills.skills_scanner import skill_scanner

_SKILL_FILENAMES = {"SKILL.md", "skill.md"}


def _skill_watch_dirs() -> list[Path]:
    try:
        cwd = Instance.worktree()
    except LookupError:
        cwd = None

    dirs = list(Constants.PathConstants.layered_extension_paths("skills", cwd=cwd))
    if dirs:
        dirs[0].mkdir(parents=True, exist_ok=True)
    return [path for path in dirs if path.exists()]


def _skill_watch_filter(change: Change, path: str) -> bool:
    """watchfiles 过滤器：只关注子目录增删 和 SKILL.md/skill.md 变更"""
    p = Path(path)

    # SKILL.md / skill.md 的增删改
    if p.name in _SKILL_FILENAMES:
        return True

    for skills_dir in _skill_watch_dirs():
        if p.parent == skills_dir and p.is_dir():
            return True
        if change == Change.deleted and p.parent == skills_dir:
            return True

    return False


class SkillWatcher:
    """Skills 目录监听器 — 生产者/消费者"""

    def __init__(self):
        self._task: Optional[asyncio.Task] = None
        self._changed = asyncio.Event()
        self._prev_names: Set[str] = set()

    async def start(self) -> None:
        await skill_scanner.scan()
        self._prev_names = {s.name for s in skill_scanner.skills}
        # 首轮必定注入
        self._changed.set()

        self._task = asyncio.create_task(self.watch(), name="skill-watcher")

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
            logger.info("SkillWatcher stopped")

    async def watch(self) -> None:
        watch_dirs = _skill_watch_dirs()
        if not watch_dirs:
            return

        try:
            async for changes in awatch(
                    *watch_dirs,
                    watch_filter=_skill_watch_filter,
            ):
                logger.info("SkillWatcher detected changes: {}", changes)
                await self.on_change()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error("SkillWatcher error: {}", e)

    async def on_change(self) -> None:
        await skill_scanner.scan()
        curr_names = {s.name for s in skill_scanner.skills}

        if curr_names != self._prev_names:
            added = curr_names - self._prev_names
            removed = self._prev_names - curr_names
            if added:
                logger.info("Skills added: {}", added)
            if removed:
                logger.info("Skills removed: {}", removed)
            self._prev_names = curr_names
            self._changed.set()
        else:
            self._changed.set()

    @property
    def is_changed(self) -> bool:
        return self._changed.is_set()

    def consume(self) -> Optional[str]:
        if not self._changed.is_set():
            return None
        self._changed.clear()
        return skill_scanner.to_system_reminder()


skill_watcher = SkillWatcher()

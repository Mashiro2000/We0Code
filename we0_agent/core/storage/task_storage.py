"""Task storage utilities for persisting task data as JSON files

Uses Pydantic models for type-safe serialization/deserialization.
"""
import asyncio
import json
import os
from pathlib import Path
from typing import List, Optional, Self, Dict, Any

import aiofiles
from loguru import logger

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.tasks import TaskV2
from we0_agent.common.exceptions.exceptions import NotFoundError
from we0_agent.core.path_resolver.path_resolver import PathResolver
from we0_agent.core.path_resolver.project_paths import ProjectPathResolver
from we0_agent.core.team.team_config import TeamConfigStore
from we0_agent.core.utils.lock import Lock

CLEANUP_THRESHOLD = 3


class TaskStorageState:
    """Lazy-initialized task storage state"""

    _instance: Optional[Self] = None
    _base_dir: Optional[Path] = None
    _default_base_dir: Optional[Path] = None
    _id_counters: Dict[str, int] = {}

    @staticmethod
    def _configured_base_dir() -> Path:
        return ProjectPathResolver.current(Constants.PathConstants.We0clawDir).sessions_dir

    @classmethod
    async def _resolve_list_dir(cls, list_id: str, *, create: bool) -> Path:
        """Resolve the directory for a specific task list."""
        team_list_dir = TeamConfigStore.team_tasks_dir(list_id)
        if TeamConfigStore.team_config_path(list_id).exists() or team_list_dir.exists():
            if create:
                team_list_dir.mkdir(parents=True, exist_ok=True)
            return team_list_dir

        list_dir = PathResolver.scoped_path(
            await cls.get_base_dir(),
            list_id,
            item_id="tasks",
        )
        if create:
            list_dir.mkdir(parents=True, exist_ok=True)
        return list_dir

    @classmethod
    async def get_base_dir(cls) -> Path:
        """Get the task storage base directory (lazy initialization)"""
        resolved = PathResolver.resolve_contextual_base_dir(
            configured_base_dir_factory=cls._configured_base_dir,
            current_base_dir=cls._base_dir,
            default_base_dir=cls._default_base_dir,
        )
        cls._base_dir = resolved.base_dir
        cls._default_base_dir = resolved.default_base_dir
        return cls._base_dir

    @classmethod
    async def get_list_dir(cls, list_id: str) -> Path:
        """Get the directory for a specific task list"""
        return await cls._resolve_list_dir(list_id, create=True)

    @classmethod
    async def get_existing_list_dir(cls, list_id: str) -> Path:
        """Resolve the directory for a specific task list without creating it."""
        return await cls._resolve_list_dir(list_id, create=False)

    @classmethod
    async def get_task_file(cls, list_id: str, task_id: str) -> Path:
        """Get the file path for a specific task"""
        list_dir = await cls.get_list_dir(list_id)
        return PathResolver.scoped_path(list_dir, task_id, suffix="json")

    @classmethod
    async def get_next_task_id(cls, list_id: str) -> str:
        """
        Get the next available task ID (incremental integer)

        Args:
            list_id: List identifier

        Returns:
            Next task ID as string
        """
        list_dir = await cls.get_list_dir(list_id)
        counter_key = list_dir.as_posix()

        if counter_key not in cls._id_counters:
            # Scan existing files to find max ID
            max_id = 0

            if list_dir.exists():
                for file_path in list_dir.glob("*.json"):
                    try:
                        task_id = int(file_path.stem)
                        if task_id > max_id:
                            max_id = task_id
                    except ValueError:
                        # Skip files with non-numeric names
                        continue

            cls._id_counters[counter_key] = max_id

        # Increment and return
        cls._id_counters[counter_key] += 1
        return str(cls._id_counters[counter_key])

    @classmethod
    async def create_task(cls, list_id: str, task_data: Dict[str, Any]) -> str:
        """
        Create a new task

        Args:
            list_id: List identifier
            task_data: Task data (without id)

        Returns:
            Created task ID
        """
        task_id = await cls.get_next_task_id(list_id)
        task = {
            "id": task_id,
            **task_data
        }

        task_file = await cls.get_task_file(list_id, task_id)

        async with await Lock.write(task_file.as_posix()):
            async with aiofiles.open(task_file, 'w', encoding='utf-8') as f:
                await f.write(json.dumps(task, indent=2, ensure_ascii=False))

        return task_id

    @classmethod
    async def get_task(cls, list_id: str, task_id: str) -> Optional[TaskV2]:
        """
        Get a single task

        Args:
            list_id: List identifier
            task_id: Task identifier

        Returns:
            TaskV2 or None if not found
        """
        task_file = await cls.get_task_file(list_id, task_id)

        if not task_file.exists():
            return None

        try:
            async with await Lock.read(task_file.as_posix()):
                async with aiofiles.open(task_file, 'r', encoding='utf-8') as f:
                    content = await f.read()
                    task_data = json.loads(content)
                    # Use Pydantic for validation and deserialization
                    return TaskV2.model_validate(task_data)
        except FileNotFoundError:
            return None
        except Exception as e:
            logger.error(f"{type(e).__name__}: {e}")
            return None

    @classmethod
    async def update_task(cls, list_id: str, task_id: str, updates: dict) -> Optional[TaskV2]:
        """
        Update a task

        Args:
            list_id: List identifier
            task_id: Task identifier
            updates: Fields to update

        Returns:
            Updated TaskV2 or None if not found
        """
        task = await cls.get_task(list_id, task_id)
        if task is None:
            return None

        # Convert TaskV2 to dict, apply updates, then validate
        task_dict = task.model_dump()
        updated_task_dict = {**task_dict, **updates}

        # Validate updated data with Pydantic
        updated_task = TaskV2.model_validate(updated_task_dict)

        task_file = await cls.get_task_file(list_id, task_id)

        # If status is deleted, physically remove the file
        if updates.get("status") == "deleted":
            async with await Lock.write(task_file.as_posix()):
                if task_file.exists():
                    os.unlink(task_file)
        else:
            # Normal update: write to file
            async with await Lock.write(task_file.as_posix()):
                async with aiofiles.open(task_file, 'w', encoding='utf-8') as f:
                    await f.write(json.dumps(updated_task.model_dump(), indent=2, ensure_ascii=False))

        return updated_task

    @classmethod
    async def get_all_tasks(cls, list_id: str) -> List[TaskV2]:
        """
        Get all tasks in a list

        Args:
            list_id: List identifier

        Returns:
            List of TaskV2
        """
        list_dir = await cls.get_list_dir(list_id)

        if not list_dir.exists():
            return []

        tasks = []
        for task_file in list_dir.glob("*.json"):
            try:
                task_id = task_file.stem
                task = await cls.get_task(list_id, task_id)
                if task:
                    tasks.append(task)
            except Exception as e:
                logger.error(f"{type(e).__name__}: {e}")
                continue

        return tasks

    @classmethod
    async def add_dependency(cls, list_id: str, blocker_id: str, blocked_id: str) -> bool:
        """
        Add a dependency relationship between tasks

        Args:
            list_id: List identifier
            blocker_id: ID of task that blocks another task
            blocked_id: ID of task that is blocked

        Returns:
            True if successful, False otherwise
        """
        blocker = await cls.get_task(list_id, blocker_id)
        blocked = await cls.get_task(list_id, blocked_id)

        if blocker is None or blocked is None:
            return False

        # Update blocker's blocks list
        blocks = blocker.blocks.copy()
        if blocked_id not in blocks:
            blocks.append(blocked_id)
            await cls.update_task(list_id, blocker_id, {"blocks": blocks})

        # Update blocked's blocked_by list
        blocked_by = blocked.blocked_by.copy()
        if blocker_id not in blocked_by:
            blocked_by.append(blocker_id)
            await cls.update_task(list_id, blocked_id, {"blocked_by": blocked_by})

        return True

    @classmethod
    async def remove_dependency(cls, list_id: str, blocker_id: str, blocked_id: str) -> bool:
        """
        Remove a dependency relationship between tasks

        Args:
            list_id: List identifier
            blocker_id: ID of task that blocks another task
            blocked_id: ID of task that is blocked

        Returns:
            True if successful, False otherwise
        """
        blocker = await cls.get_task(list_id, blocker_id)
        blocked = await cls.get_task(list_id, blocked_id)

        if blocker is None or blocked is None:
            return False

        # Remove from blocker's blocks list
        blocks = blocker.blocks.copy()
        if blocked_id in blocks:
            blocks.remove(blocked_id)
            await cls.update_task(list_id, blocker_id, {"blocks": blocks})

        # Remove from blocked's blocked_by list
        blocked_by = blocked.blocked_by.copy()
        if blocker_id in blocked_by:
            blocked_by.remove(blocker_id)
            await cls.update_task(list_id, blocked_id, {"blocked_by": blocked_by})

        return True

    @classmethod
    async def remove_task(cls, list_id: str, task_id: str) -> None:
        """
        Remove a task file (physical deletion)

        Args:
            list_id: List identifier
            task_id: Task identifier

        Raises:
            NotFoundError: When task file is not found
        """
        task_file = await cls.get_task_file(list_id, task_id)

        try:
            os.unlink(task_file)
        except FileNotFoundError as e:
            raise NotFoundError(f"Resource not found: {e.filename}")
        except Exception as e:
            raise e

    @classmethod
    async def delete_list(cls, list_id: str) -> None:
        """
        Delete entire task list directory (async)

        Args:
            list_id: List identifier
        """

        list_dir = await cls.get_existing_list_dir(list_id)

        if list_dir.exists():
            try:
                # 异步删除所有任务文件
                for task_file in list_dir.glob("*.json"):
                    await asyncio.to_thread(task_file.unlink)

                # 异步删除目录
                await asyncio.to_thread(list_dir.rmdir)
                logger.info(f"Deleted task list directory: {list_dir}")
            except Exception as e:
                logger.error(f"Failed to delete task list directory {list_dir}: {e}")
                raise e

    @classmethod
    async def cleanup_if_all_tasks_completed(cls, list_id: str) -> bool:
        """Delete a small task list once every remaining task is completed."""
        list_dir = await cls.get_existing_list_dir(list_id)
        if not list_dir.exists():
            return False

        json_files = list(list_dir.glob("*.json"))
        if not json_files:
            return False

        # Preserve the existing small-list-only auto-cleanup behavior.
        if len(json_files) > CLEANUP_THRESHOLD + 1:
            return False

        all_tasks = await cls.get_all_tasks(list_id)
        if not all_tasks or any(task.status != "completed" for task in all_tasks):
            return False

        await cls.delete_list(list_id)
        logger.info(f"All remaining tasks completed, cleaned up list: {list_id}")
        return True

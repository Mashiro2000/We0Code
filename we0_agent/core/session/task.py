from typing import List, Optional

from loguru import logger

from we0_agent.common.domain.entities.tasks import (
    TaskV2,
    TaskSummary,
    TaskCreateInput,
    TaskCreateOutput,
    TaskUpdateInput,
    TaskUpdateOutput
)
from we0_agent.core.storage.task_storage import TaskStorageState
from we0_agent.core.team.teammate_manager import teammate_manager


class TaskSession:
    """Task session layer for business logic"""

    @staticmethod
    def list_id_for_session(session_id: str) -> str:
        """Resolve the task list ID shared by the current session."""
        return teammate_manager.team_name_for_session(session_id) or session_id

    @staticmethod
    def cleanup_list_id_for_idle_session(session_id: str) -> Optional[str]:
        """Resolve which task list may be auto-cleaned when a session becomes idle."""
        team_info = teammate_manager.get_by_session(session_id)
        if team_info is None:
            return session_id
        if team_info.is_lead:
            return team_info.team_name
        return None

    @staticmethod
    async def create(input_data: TaskCreateInput) -> TaskCreateOutput:
        """
        Create a new task

        Args:
            input_data: Task creation input

        Returns:
            TaskCreateOutput with task summary
        """
        try:
            # Use Pydantic model_dump() with defaults for new task
            task_data = {
                **input_data.model_dump(exclude={"list_id"}),
                "status": "pending",
                "owner": None,
                "blocks": [],
                "blocked_by": [],
            }

            task_id = await TaskStorageState.create_task(input_data.list_id, task_data)

            return TaskCreateOutput(
                task=TaskSummary(id=task_id, subject=input_data.subject)
            )
        except Exception as e:
            logger.error(f"{type(e).__name__}: {e}")
            raise e

    @staticmethod
    async def get(list_id: str, task_id: str) -> Optional[TaskV2]:
        """
        Get a single task

        Args:
            list_id: List identifier
            task_id: Task identifier

        Returns:
            TaskV2 or None if not found
        """
        try:
            # Storage layer now returns TaskV2 directly
            return await TaskStorageState.get_task(list_id, task_id)
        except Exception as e:
            logger.error(f"{type(e).__name__}: {e}")
            return None

    @staticmethod
    async def update(input_data: TaskUpdateInput) -> TaskUpdateOutput:
        """
        Update a task

        Args:
            input_data: Task update input

        Returns:
            TaskUpdateOutput with update summary
        """
        try:
            # Get existing task
            task = await TaskStorageState.get_task(input_data.list_id, input_data.task_id)
            if task is None:
                return TaskUpdateOutput(
                    success=False,
                    task_id=input_data.task_id,
                    updated_fields=[],
                    error="Task not found"
                )

            updated_fields = []
            updates = {}

            # Update simple fields
            if input_data.subject is not None and input_data.subject != task.subject:
                updates["subject"] = input_data.subject
                updated_fields.append("subject")

            if input_data.description is not None and input_data.description != task.description:
                updates["description"] = input_data.description
                updated_fields.append("description")

            if input_data.active_form is not None and input_data.active_form != task.active_form:
                updates["active_form"] = input_data.active_form
                updated_fields.append("active_form")

            if input_data.owner is not None and input_data.owner != task.owner:
                updates["owner"] = input_data.owner
                updated_fields.append("owner")

            # Update metadata
            if input_data.metadata is not None:
                current_metadata = task.metadata or {}
                new_metadata = {**current_metadata}
                for key, value in input_data.metadata.items():
                    if value is None:
                        new_metadata.pop(key, None)
                    else:
                        new_metadata[key] = value
                updates["metadata"] = new_metadata
                updated_fields.append("metadata")

            # Update status
            status_change = None
            if input_data.status is not None and input_data.status != task.status:
                status_change = {
                    "from": task.status,
                    "to": input_data.status
                }
                updates["status"] = input_data.status
                updated_fields.append("status")

            # Handle dependencies: addBlocks
            if input_data.add_blocks:
                current_blocks = task.blocks
                new_blocks = [bid for bid in input_data.add_blocks if bid not in current_blocks]
                for blocked_id in new_blocks:
                    await TaskStorageState.add_dependency(input_data.list_id, input_data.task_id, blocked_id)
                if new_blocks:
                    updated_fields.append("blocks")

            # Handle dependencies: addBlockedBy
            if input_data.add_blocked_by:
                current_blocked_by = task.blocked_by
                new_blocked_by = [bid for bid in input_data.add_blocked_by if bid not in current_blocked_by]
                for blocker_id in new_blocked_by:
                    await TaskStorageState.add_dependency(input_data.list_id, blocker_id, input_data.task_id)
                if new_blocked_by:
                    updated_fields.append("blocked_by")

            # Auto-cleanup: remove all dependencies BEFORE updating task (especially for deleted status)
            if input_data.status in ["completed", "deleted"]:
                # Use current task object (before deletion) to get dependency info
                # Clean up tasks blocked by this task (remove their blocked_by)
                for blocked_id in task.blocks:
                    await TaskStorageState.remove_dependency(
                        input_data.list_id,
                        input_data.task_id,
                        blocked_id
                    )

                # Clean up tasks blocking this task (remove their blocks)
                for blocker_id in task.blocked_by:
                    await TaskStorageState.remove_dependency(
                        input_data.list_id,
                        blocker_id,
                        input_data.task_id
                    )

            # Apply simple updates (this may delete the file if status is deleted)
            if updates:
                await TaskStorageState.update_task(input_data.list_id, input_data.task_id, updates)

            return TaskUpdateOutput(
                success=True,
                task_id=input_data.task_id,
                updated_fields=updated_fields,
                status_change=(
                    {key: value for key, value in status_change.items()}
                    if status_change is not None
                    else None
                ),
            )

        except Exception as e:
            logger.error(f"{type(e).__name__}: {e}")
            return TaskUpdateOutput(
                success=False,
                task_id=input_data.task_id,
                updated_fields=[],
                error=str(e)
            )

    @staticmethod
    async def list_all(list_id: str) -> List[TaskV2]:
        """
        Get all tasks in a list

        Args:
            list_id: List identifier

        Returns:
            List of TaskV2
        """
        try:
            # Storage layer now returns List[TaskV2] directly
            return await TaskStorageState.get_all_tasks(list_id)
        except Exception as e:
            logger.error(f"{type(e).__name__}: {e}")
            return []

    @staticmethod
    async def cleanup_completed_list_for_idle_session(session_id: str) -> bool:
        """Delete a fully completed task list after the owning session goes idle."""
        list_id = TaskSession.cleanup_list_id_for_idle_session(session_id)
        if list_id is None:
            return False
        try:
            return await TaskStorageState.cleanup_if_all_tasks_completed(list_id)
        except Exception as e:
            logger.error(f"{type(e).__name__}: {e}")
            return False

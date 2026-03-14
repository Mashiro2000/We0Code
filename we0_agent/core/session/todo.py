from typing import List

from loguru import logger

from we0_agent.common.domain.entities.todos import TodoInfo, TodoUpdateInput
from we0_agent.core.storage.todo_storage import TodoStorageState


class TodoSession:

    @staticmethod
    async def update(input_data: TodoUpdateInput):
        """
        Update todos for a session

        Args:
            input_data: Contains session_id and todos list
        """
        # input_data.todos is already List[TodoInfo] (Pydantic validated)
        await TodoStorageState.write(input_data.session_id, input_data.todos)

    @staticmethod
    async def get(session_id: str) -> List[TodoInfo]:
        """
        Get todos for a session

        Args:
            session_id: Session identifier

        Returns:
            List of TodoInfo, or empty list if not found
        """
        try:
            # Storage layer now returns List[TodoInfo] directly
            return await TodoStorageState.read(session_id)
        except Exception as e:
            logger.error(f"{type(e).__name__}: {e}")
            return []

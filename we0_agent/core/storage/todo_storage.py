"""Storage utilities for persisting todo data as JSON files

Uses Pydantic models for type-safe serialization/deserialization.
"""
import json
import os
from pathlib import Path
from typing import List, Optional, Self

import aiofiles
from loguru import logger

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.todos import TodoInfo
from we0_agent.common.exceptions.exceptions import NotFoundError
from we0_agent.core.utils.lock import Lock


class TodoStorageState:
    """Lazy-initialized storage state"""

    _instance: Optional[Self] = None
    _base_dir: Optional[Path] = None

    @classmethod
    async def get_base_dir(cls) -> Path:
        """Get the storage directory (lazy initialization)"""
        if cls._base_dir is None:
            cls._base_dir = Path(Constants.PathConstants.TodoStoragePath)
            cls._base_dir.mkdir(parents=True, exist_ok=True)
        return cls._base_dir

    @classmethod
    async def remove(cls, session_id: str) -> None:

        storage_dir = await cls.get_base_dir()
        target = storage_dir.joinpath(session_id).with_suffix('.json')
        try:
            os.unlink(target)
        except FileNotFoundError as e:
            raise NotFoundError(f"Resource not found: {e.filename}")
        except Exception as e:
            # Re-raise other exceptions as-is
            raise e

    @classmethod
    async def read(cls, session_id: str) -> List[TodoInfo]:
        """
        Read todos and deserialize to TodoInfo list

        Args:
            session_id: Session identifier

        Returns:
            List of TodoInfo, or empty list if not found
        """
        storage_dir = await cls.get_base_dir()
        target = storage_dir.joinpath(session_id).with_suffix('.json')
        try:
            async with await Lock.read(target.as_posix()):
                async with aiofiles.open(target, 'r', encoding='utf-8') as f:
                    content = await f.read()
                    todos_data = json.loads(content)
                    # Use Pydantic for validation and deserialization
                    return [TodoInfo.model_validate(todo) for todo in todos_data]
        except FileNotFoundError:
            # Return empty list instead of raising exception
            return []
        except Exception as e:
            logger.error(f"{type(e).__name__}: {e}")
            return []

    @classmethod
    async def write(cls, session_id: str, todos: List[TodoInfo]) -> None:
        """
        Write todos list to storage

        Args:
            session_id: Session identifier
            todos: List of TodoInfo to persist
        """
        storage_dir = await cls.get_base_dir()
        target = storage_dir.joinpath(session_id).with_suffix('.json')
        try:
            # Ensure parent directory exists
            target.parent.mkdir(parents=True, exist_ok=True)

            # Use Pydantic for serialization
            todos_data = [todo.model_dump() for todo in todos]

            async with await Lock.write(target.as_posix()):
                async with aiofiles.open(target, 'w', encoding='utf-8') as f:
                    await f.write(json.dumps(todos_data, indent=2, ensure_ascii=False))
        except Exception as e:
            logger.error(f"{type(e).__name__}: {e}")
            raise e

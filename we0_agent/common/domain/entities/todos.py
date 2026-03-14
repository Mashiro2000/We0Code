"""Todo domain entities

Domain models for todo management system.
"""
from typing import List, Literal

from pydantic import BaseModel, Field


class TodoInfo(BaseModel):
    """Todo item entity"""
    content: str = Field(..., description="Brief description of the task")
    status: Literal["pending", "in_progress", "completed", "cancelled"] = Field(
        ...,
        description="Current status of the task: pending, in_progress, completed, cancelled"
    )
    priority: Literal["high", "medium", "low"] = Field(
        ...,
        description="Priority level of the task: high, medium, low"
    )
    id: str = Field(..., description="Unique identifier for the todo item")


class TodoUpdateInput(BaseModel):
    """Input for updating todos"""
    session_id: str = Field(..., description="Session identifier")
    todos: List[TodoInfo] = Field(..., description="List of todo items")

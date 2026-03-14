"""Task domain entities

Domain models for task management system (Task v2).
"""
from typing import List, Literal, Optional, Dict, Any

from pydantic import BaseModel, Field


class TaskV2(BaseModel):
    """Task v2 data model"""
    id: str = Field(..., description="Unique identifier")
    subject: str = Field(..., description="Task brief title")
    description: str = Field(..., description="Detailed description")
    active_form: Optional[str] = Field(None, description="Present continuous form shown in spinner when in_progress")
    owner: Optional[str] = Field(None, description="Owner of the task (for multi-agent scenarios)")
    status: Literal["pending", "in_progress", "completed", "deleted"] = Field(..., description="Task status")
    blocks: List[str] = Field(default_factory=list, description="List of task IDs that this task blocks")
    blocked_by: List[str] = Field(default_factory=list, description="List of task IDs that block this task")
    metadata: Optional[Dict[str, Any]] = Field(None, description="Arbitrary metadata")


class TaskSummary(BaseModel):
    """Task summary for create output"""
    id: str = Field(..., description="Task identifier")
    subject: str = Field(..., description="Task title")


class TaskCreateInput(BaseModel):
    """Input for creating a task"""
    list_id: str = Field(..., description="List identifier")
    subject: str = Field(..., description="Task brief title")
    description: str = Field(..., description="Detailed description")
    active_form: Optional[str] = Field(default=None, description="Present continuous form shown in spinner")
    metadata: Optional[Dict[str, Any]] = Field(default=None, description="Arbitrary metadata")


class TaskCreateOutput(BaseModel):
    """Output for creating a task"""
    task: TaskSummary = Field(..., description="Created task summary")


class TaskUpdateInput(BaseModel):
    """Input for updating a task"""
    list_id: str = Field(..., description="List identifier")
    task_id: str = Field(..., description="Task identifier")
    subject: Optional[str] = Field(None, description="New subject")
    description: Optional[str] = Field(None, description="New description")
    active_form: Optional[str] = Field(None, description="New active_form")
    status: Optional[Literal["pending", "in_progress", "completed", "deleted"]] = Field(None, description="New status")
    add_blocks: Optional[List[str]] = Field(None, description="Task IDs to add to blocks list")
    add_blocked_by: Optional[List[str]] = Field(None, description="Task IDs to add to blocked_by list")
    owner: Optional[str] = Field(None, description="New owner")
    metadata: Optional[Dict[str, Any]] = Field(None, description="Metadata to merge")


class TaskUpdateOutput(BaseModel):
    """Output for updating a task"""
    success: bool = Field(..., description="Whether update succeeded")
    task_id: str = Field(..., description="Task identifier")
    updated_fields: List[str] = Field(default_factory=list, description="List of updated field names")
    status_change: Optional[Dict[str, str]] = Field(default=None, description="Status change (from → to)")
    error: Optional[str] = Field(default=None, description="Error message if failed")

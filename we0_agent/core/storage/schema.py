from __future__ import annotations

from typing import Optional

from sqlmodel import Field, SQLModel


class SessionRow(SQLModel, table=True):
    """Session table"""
    __tablename__ = "session"

    id: str = Field(primary_key=True)
    project_id: str = Field(index=True)
    parent_id: Optional[str] = Field(default=None, index=True)
    slug: str
    directory: str
    title: str
    version: str
    share_url: Optional[str] = None
    summary_additions: Optional[int] = None
    summary_deletions: Optional[int] = None
    summary_files: Optional[int] = None
    summary_diffs: Optional[str] = None        # JSON blob (Snapshot.FileDiff[])
    revert: Optional[str] = None               # JSON blob
    permission: Optional[str] = None           # JSON blob (PermissionNext.Ruleset)
    time_created: Optional[int] = None
    time_updated: Optional[int] = None
    time_compacting: Optional[int] = None
    time_archived: Optional[int] = None


class MessageRow(SQLModel, table=True):
    """Message table"""
    __tablename__ = "message"

    id: str = Field(primary_key=True)
    session_id: str = Field(index=True)
    data: str                                   # JSON blob
    time_created: Optional[int] = None
    time_updated: Optional[int] = None


class PartRow(SQLModel, table=True):
    """Part table"""
    __tablename__ = "part"

    id: str = Field(primary_key=True)
    message_id: str = Field(index=True)
    session_id: str = Field(index=True)
    data: str                                   # JSON blob
    time_created: Optional[int] = None
    time_updated: Optional[int] = None

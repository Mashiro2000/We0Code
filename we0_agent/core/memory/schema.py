"""Memory storage schema — 1:1 with Alma's MemoryService tables.

- ``memories`` table: content + metadata (via SQLModel/aiosqlite)
- ``memory_embeddings`` virtual table: vec0 vectors (raw SQL)
- ``memory_metadata`` table: key-value store for embedding model tracking
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import Column, String
from sqlmodel import Field, SQLModel


class MemoryRow(SQLModel, table=True):
    """Persistent memory entry. 1:1 with Alma's memories table."""

    __tablename__ = "memories"

    id: str = Field(primary_key=True)
    content: str
    # "metadata" is reserved by SQLAlchemy → use metadata_ in Python, maps to "metadata" column in DB
    metadata_: str = Field(default="{}", sa_column=Column("metadata", String, default="{}"))
    session_id: Optional[str] = Field(default=None, index=True)
    message_id: Optional[str] = Field(default=None)
    user_id: Optional[str] = Field(default=None, index=True)
    created_at: str = Field(index=True)
    updated_at: str = Field(index=True)


# ---------------------------------------------------------------------------
# vec0 virtual table SQL
# ---------------------------------------------------------------------------

VEC_TABLE_SQL = """\
CREATE VIRTUAL TABLE IF NOT EXISTS memory_embeddings USING vec0(
    memory_id TEXT PRIMARY KEY,
    embedding FLOAT[{dimensions}]
)"""

VEC_INSERT_SQL = """ \
                 INSERT INTO memory_embeddings (memory_id, embedding)
                 VALUES (?, ?)"""

VEC_UPDATE_SQL = """ \
                 UPDATE memory_embeddings
                 SET embedding = ?
                 WHERE memory_id = ?"""

VEC_DELETE_SQL = """ \
                 DELETE
                 FROM memory_embeddings
                 WHERE memory_id = ?"""

# A4 fix: avoid alias reference in WHERE — use the expression directly
VEC_SEARCH_SQL = """ \
                 SELECT memory_id, 1 - vec_distance_cosine(embedding, ?) as score
                 FROM memory_embeddings
                 WHERE 1 - vec_distance_cosine(embedding, ?) >= ?
                 ORDER BY score DESC LIMIT ?"""

# ---------------------------------------------------------------------------
# memory_metadata table (tracks embedding model for change detection)
# ---------------------------------------------------------------------------

METADATA_TABLE_SQL = """ \
                     CREATE TABLE IF NOT EXISTS memory_metadata
                     (
                         key
                         TEXT
                         PRIMARY
                         KEY,
                         value
                         TEXT
                         NOT
                         NULL
                     )"""

METADATA_GET_SQL = "SELECT value FROM memory_metadata WHERE key = ?"
METADATA_SET_SQL = "INSERT OR REPLACE INTO memory_metadata (key, value) VALUES (?, ?)"

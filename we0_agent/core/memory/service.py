"""MemoryService — per-project async CRUD + vector search.

1:1 with Alma's MemoryService (beautified.js L1142-1438).
Per-project isolation via db path keyed by Instance.project().id.

Usage::

    await MemoryService.init()
    entry = await MemoryService.add("User prefers Python")
    results = await MemoryService.search("programming language")
"""
from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from loguru import logger
from pydantic import BaseModel, Field
from sqlalchemy import func as sa_func, or_
from sqlmodel import col, select

from we0_agent.common.constants.constants import Constants
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.memory.embedding import EmbeddingConfig, generate_embedding
from we0_agent.core.memory.schema import (
    METADATA_GET_SQL,
    METADATA_SET_SQL,
    METADATA_TABLE_SQL,
    MemoryRow,
    VEC_DELETE_SQL,
    VEC_INSERT_SQL,
    VEC_SEARCH_SQL,
    VEC_TABLE_SQL,
    VEC_UPDATE_SQL,
)
from we0_agent.core.project.instance import Instance
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.storage import db as storage_db


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

class MemoryMetadata(BaseModel):
    source: str = "auto"
    tags: List[str] = Field(default_factory=list)
    importance: float = 0.5
    durability: str = "permanent"
    access_count: int = 0
    last_accessed_at: Optional[str] = None


class MemoryEntry(BaseModel):
    id: str
    content: str
    metadata: MemoryMetadata
    session_id: Optional[str] = None
    user_id: Optional[str] = None
    created_at: str
    updated_at: str
    score: float = 0.0


# ---------------------------------------------------------------------------
# Per-project vec0 connection pool
# ---------------------------------------------------------------------------

_vec_connections: Dict[str, sqlite3.Connection] = {}
_vec_lock = asyncio.Lock()
_EMBEDDING_MODEL_KEY = "embedding_model"
_VEC_TABLE_SCHEMA_SQL = (
    "SELECT sql FROM sqlite_master WHERE name = 'memory_embeddings'"
)


def _get_vec_db() -> sqlite3.Connection:
    db_path = _db_path()
    if db_path not in _vec_connections:
        import sqlite_vec  # heavy dep — only load when memory is actually enabled
        conn = sqlite3.connect(db_path, check_same_thread=False)
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
        _vec_connections[db_path] = conn
    return _vec_connections[db_path]


def _db_path() -> str:
    instance_id = Instance.project().id
    data_dir = Path(Constants.PathConstants.StoragePath)
    data_dir.mkdir(parents=True, exist_ok=True)
    return (data_dir / f"{instance_id}.db").as_posix()


async def _vec_exec(sql: str, params: tuple = ()) -> None:
    async with _vec_lock:
        conn = _get_vec_db()
        await asyncio.to_thread(conn.execute, sql, params)
        await asyncio.to_thread(conn.commit)


async def _vec_query(sql: str, params: tuple = ()) -> list:
    async with _vec_lock:
        conn = _get_vec_db()
        return await asyncio.to_thread(lambda: conn.execute(sql, params).fetchall())


async def _vec_scalar(sql: str, params: tuple = ()) -> Optional[str]:
    async with _vec_lock:
        conn = _get_vec_db()
        row = await asyncio.to_thread(lambda: conn.execute(sql, params).fetchone())
        return row[0] if row else None


# ---------------------------------------------------------------------------
# MemoryService
# ---------------------------------------------------------------------------

class MemoryService:
    """Per-project memory CRUD + vector search. All methods static."""

    # ------------------------------------------------------------------
    # Init
    # ------------------------------------------------------------------

    @staticmethod
    async def init() -> None:
        """Ensure tables exist. Detect embedding model changes. Skip if disabled."""
        if not MemoryService._is_memory_enabled():
            logger.info("[Memory] disabled in settings, skipping init")
            return

        await storage_db.init()
        config = MemoryService._load_embedding_config()

        await _vec_exec(METADATA_TABLE_SQL)
        if await MemoryService._read_table_dimensions() is None:
            await _vec_exec(VEC_TABLE_SQL.format(dimensions=config.dimensions))

        stored_model = await MemoryService.get_stored_embedding_model()
        if not stored_model:
            await MemoryService.set_stored_embedding_model(config.model)
        elif stored_model != config.model:
            logger.warning(
                "[Memory] embedding model changed {} -> {}. Manual rebuild is required to reuse existing vectors.",
                stored_model,
                config.model,
            )

        logger.info("[Memory] init model={} dims={} db={}", config.model, config.dimensions, _db_path())

    @staticmethod
    def is_initialized() -> bool:
        try:
            return _db_path() in _vec_connections
        except Exception:
            return False

    @staticmethod
    async def _ensure_dimensions(embedding_len: int) -> None:
        """Mirror Alma: only recreate the vec table when it is empty."""
        config = MemoryService._load_embedding_config()
        if embedding_len != config.dimensions:
            raise ValueError(
                f"embedding dimension mismatch: got {embedding_len}, expected {config.dimensions}"
            )

        table_dimensions = await MemoryService._read_table_dimensions()
        if table_dimensions == embedding_len:
            return

        row_count = await _vec_scalar("SELECT COUNT(*) FROM memory_embeddings")
        if int(row_count or "0") > 0:
            logger.warning(
                "[Memory] vec table dimensions {} differ from embedding dimensions {}, "
                "but table is not empty; manual rebuild is required.",
                table_dimensions,
                embedding_len,
            )
            return

        logger.info(
            "[Memory] recreating empty vec table with {} dimensions (was {})",
            embedding_len,
            table_dimensions if table_dimensions is not None else "missing",
        )
        await _vec_exec("DROP TABLE IF EXISTS memory_embeddings")
        await _vec_exec(VEC_TABLE_SQL.format(dimensions=embedding_len))

    # ------------------------------------------------------------------
    # Add
    # ------------------------------------------------------------------

    @staticmethod
    async def add(
            content: str,
            *,
            session_id: Optional[str] = None,
            message_id: Optional[str] = None,
            user_id: Optional[str] = None,
            metadata: Optional[Dict[str, Any]] = None,
            embedding: Optional[List[float]] = None,
    ) -> MemoryEntry:
        """Add a memory. Pass pre-computed ``embedding`` to avoid redundant API call."""
        meta = MemoryMetadata(**(metadata or {}))
        now = datetime.now(timezone.utc).isoformat()
        mid = str(uuid.uuid4())

        if embedding is None:
            config = MemoryService._load_embedding_config()
            embedding = await generate_embedding(content, config)
        await MemoryService._ensure_dimensions(len(embedding))

        row = MemoryRow(
            id=mid, content=content,
            metadata_=meta.model_dump_json(),
            session_id=session_id, message_id=message_id,
            user_id=user_id,
            created_at=now, updated_at=now,
        )

        async for session in storage_db.get_session():
            session.add(row)
            await session.commit()

        await _vec_exec(VEC_INSERT_SQL, (mid, json.dumps(embedding)))

        logger.info("[Memory] added id={} content={}", mid, content[:50])
        return MemoryEntry(
            id=mid, content=content, metadata=meta,
            session_id=session_id, user_id=user_id,
            created_at=now, updated_at=now,
        )

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    @staticmethod
    async def search(
            query: str,
            *,
            limit: int = 5,
            threshold: float = 0.1,
            user_id: Optional[str] = None,
            user_ids: Optional[List[str]] = None,
            session_id: Optional[str] = None,
            tags: Optional[List[str]] = None,
            embedding: Optional[List[float]] = None,
    ) -> List[MemoryEntry]:
        """Search memories. Pass pre-computed ``embedding`` to avoid redundant API call."""
        if embedding is None:
            config = MemoryService._load_embedding_config()
            embedding = await generate_embedding(query, config)
        await MemoryService._ensure_dimensions(len(embedding))
        vec_json = json.dumps(embedding)

        # VEC_SEARCH_SQL takes embedding twice (SELECT alias + WHERE expression)
        rows = await _vec_query(VEC_SEARCH_SQL, (vec_json, vec_json, threshold, limit))
        if not rows:
            return []

        score_map = {r[0]: r[1] for r in rows}
        memory_ids = list(score_map.keys())

        results: List[MemoryEntry] = []
        async for session in storage_db.get_session():
            stmt = select(MemoryRow).where(col(MemoryRow.id).in_(memory_ids))
            scoped_user_ids = list(dict.fromkeys(user_ids or ([user_id] if user_id else [])))
            if scoped_user_ids:
                stmt = stmt.where(or_(
                    col(MemoryRow.user_id).is_(None),
                    col(MemoryRow.user_id).in_(scoped_user_ids),
                ))
            if session_id:
                stmt = stmt.where(col(MemoryRow.session_id) == session_id)
            db_rows = (await session.execute(stmt)).scalars().all()

            now = datetime.now(timezone.utc).isoformat()
            for row in db_rows:
                meta = MemoryMetadata.model_validate_json(row.metadata_)
                if tags and not any(tag in meta.tags for tag in tags):
                    continue

                # Update accessCount + lastAccessedAt (Alma L1352-1362)
                meta.access_count += 1
                meta.last_accessed_at = now
                row.metadata_ = meta.model_dump_json()
                row.updated_at = now
                session.add(row)

                results.append(MemoryEntry(
                    id=row.id, content=row.content, metadata=meta,
                    session_id=row.session_id, user_id=row.user_id,
                    created_at=row.created_at, updated_at=row.updated_at,
                    score=score_map.get(row.id, 0.0),
                ))
            await session.commit()

        results.sort(key=lambda e: e.score, reverse=True)
        logger.info("[Memory] search results={} query={}", len(results), query[:50])
        return results

    # ------------------------------------------------------------------
    # Delete
    # ------------------------------------------------------------------

    @staticmethod
    async def delete(memory_id: str) -> bool:
        """Vec0 first → SQLModel second."""
        await _vec_exec(VEC_DELETE_SQL, (memory_id,))

        async for session in storage_db.get_session():
            row = (await session.execute(select(MemoryRow).where(col(MemoryRow.id) == memory_id))).scalars().first()
            if not row:
                return False
            await session.delete(row)
            await session.commit()

        logger.info("[Memory] deleted id={}", memory_id)
        return True

    # ------------------------------------------------------------------
    # Update (Alma L1390-1405)
    # ------------------------------------------------------------------

    @staticmethod
    async def update(
            memory_id: str,
            content: str,
            *,
            metadata: Optional[Dict[str, Any]] = None,
    ) -> Optional[MemoryEntry]:
        """Update memory content and re-embed."""
        entry: Optional[MemoryEntry] = None
        async for session in storage_db.get_session():
            row = (await session.execute(select(MemoryRow).where(col(MemoryRow.id) == memory_id))).scalars().first()
            if not row:
                return None
            now = datetime.now(timezone.utc).isoformat()
            row.content = content
            row.updated_at = now
            if metadata:
                existing = MemoryMetadata.model_validate_json(row.metadata_)
                merged = existing.model_dump()
                merged.update(metadata)
                row.metadata_ = MemoryMetadata(**merged).model_dump_json()
            session.add(row)
            await session.commit()
            # Build result inside session to avoid DetachedInstanceError
            meta = MemoryMetadata.model_validate_json(row.metadata_)
            entry = MemoryEntry(
                id=row.id, content=row.content, metadata=meta,
                session_id=row.session_id, user_id=row.user_id,
                created_at=row.created_at, updated_at=row.updated_at,
            )

        if entry is None:
            return None

        # Re-embed
        config = MemoryService._load_embedding_config()
        new_embedding = await generate_embedding(content, config)
        await _vec_exec(VEC_UPDATE_SQL, (json.dumps(new_embedding), memory_id))

        logger.info("[Memory] updated id={}", memory_id)
        return entry

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    @staticmethod
    async def get_all(
            *,
            limit: int = 100,
            offset: int = 0,
            user_id: Optional[str] = None,
            session_id: Optional[str] = None,
    ) -> List[MemoryEntry]:
        results: List[MemoryEntry] = []
        async for session in storage_db.get_session():
            stmt = (
                select(MemoryRow)
                .order_by(col(MemoryRow.updated_at).desc())
                .offset(offset)
                .limit(limit)
            )
            if user_id:
                stmt = stmt.where(col(MemoryRow.user_id) == user_id)
            if session_id:
                stmt = stmt.where(col(MemoryRow.session_id) == session_id)
            for row in (await session.execute(stmt)).scalars().all():
                meta = MemoryMetadata.model_validate_json(row.metadata_)
                results.append(MemoryEntry(
                    id=row.id, content=row.content, metadata=meta,
                    session_id=row.session_id, user_id=row.user_id,
                    created_at=row.created_at, updated_at=row.updated_at,
                ))
        return results

    @staticmethod
    async def get(memory_id: str, *, user_id: Optional[str] = None) -> Optional[MemoryEntry]:
        async for session in storage_db.get_session():
            stmt = select(MemoryRow).where(col(MemoryRow.id) == memory_id)
            if user_id:
                stmt = stmt.where(or_(
                    col(MemoryRow.user_id).is_(None),
                    col(MemoryRow.user_id) == user_id,
                ))
            row = (await session.execute(stmt)).scalars().first()
            if not row:
                return None
            meta = MemoryMetadata.model_validate_json(row.metadata_)
            return MemoryEntry(
                id=row.id, content=row.content, metadata=meta,
                session_id=row.session_id, user_id=row.user_id,
                created_at=row.created_at, updated_at=row.updated_at,
            )
        return None

    @staticmethod
    async def count(*, user_id: Optional[str] = None) -> int:
        async for session in storage_db.get_session():
            stmt = select(sa_func.count()).select_from(MemoryRow)
            if user_id:
                stmt = stmt.where(col(MemoryRow.user_id) == user_id)
            result = await session.execute(stmt)
            return int(result.scalar_one())
        return 0

    @staticmethod
    async def get_stats() -> Dict[str, Any]:
        by_source: Dict[str, int] = {}
        by_session: Dict[str, int] = {}

        async for session in storage_db.get_session():
            rows = (await session.execute(select(MemoryRow))).scalars().all()
            for row in rows:
                meta = MemoryMetadata.model_validate_json(row.metadata_)
                source = meta.source or "unknown"
                by_source[source] = by_source.get(source, 0) + 1
                if row.session_id:
                    by_session[row.session_id] = by_session.get(row.session_id, 0) + 1
            return {
                "total": len(rows),
                "by_source": by_source,
                "by_session": by_session,
            }
        return {"total": 0, "by_source": {}, "by_session": {}}

    @staticmethod
    async def get_stored_embedding_model() -> Optional[str]:
        return await _vec_scalar(METADATA_GET_SQL, (_EMBEDDING_MODEL_KEY,))

    @staticmethod
    async def set_stored_embedding_model(model: str) -> None:
        await _vec_exec(METADATA_SET_SQL, (_EMBEDDING_MODEL_KEY, model))

    @staticmethod
    async def has_embedding_model_changed() -> bool:
        stored_model = await MemoryService.get_stored_embedding_model()
        if not stored_model:
            return False
        return stored_model != MemoryService._load_embedding_config().model

    @staticmethod
    async def rebuild_embeddings() -> dict[str, Any]:
        config = MemoryService._load_embedding_config()
        try:
            await MemoryService._rebuild_vector_index(
                config,
                reason=f"manual rebuild for model={config.model}",
            )
            await MemoryService.set_stored_embedding_model(config.model)
        except Exception as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True}

    # ------------------------------------------------------------------
    # Config
    # ------------------------------------------------------------------

    @staticmethod
    def _load_embedding_config() -> EmbeddingConfig:
        """Resolve embedding provider/model from settings + models.toml provider config."""
        emb = SettingsStore.current().embedding
        provider_id = emb.provider_id or "openai"
        model_card = model_card_manager.find_model(
            emb.model_id,
            provider_id,
            kind="embedding",
        )
        provider = model_card_manager.get_active_provider(model_card.provider_id)
        model = f"{provider.family}/{model_card.id}"
        api_key = emb.api_key.get_secret_value().strip() if emb.api_key is not None else ""
        api_base = (emb.api_base or "").strip()
        return EmbeddingConfig(
            model=model,
            dimensions=emb.dimensions,
            api_key=api_key or provider.api_key or None,
            base_url=api_base or provider.base_url or None,
        )

    @staticmethod
    def _is_memory_enabled() -> bool:
        return SettingsStore.current().memory.enabled

    @staticmethod
    async def _read_table_dimensions() -> Optional[int]:
        schema_sql = await _vec_scalar(_VEC_TABLE_SCHEMA_SQL)
        return MemoryService._parse_dimensions_from_schema(schema_sql)

    @staticmethod
    def _parse_dimensions_from_schema(schema_sql: Optional[str]) -> Optional[int]:
        if not schema_sql:
            return None
        match = re.search(r"FLOAT\[(\d+)]", schema_sql)
        return int(match.group(1)) if match else None

    @staticmethod
    async def _rebuild_vector_index(config: EmbeddingConfig, *, reason: str) -> None:
        logger.warning("[Memory] rebuilding vec index: {}", reason)

        async for session in storage_db.get_session():
            rows = (await session.execute(select(MemoryRow))).scalars().all()
            memory_rows = [(row.id, row.content) for row in rows]
            break
        else:
            memory_rows = []

        embeddings: List[tuple[str, str]] = []
        for memory_id, content in memory_rows:
            embedding = await generate_embedding(content, config)
            if len(embedding) != config.dimensions:
                raise ValueError(
                    f"rebuilt embedding dimension mismatch for memory {memory_id}: "
                    f"got {len(embedding)}, expected {config.dimensions}"
                )
            embeddings.append((memory_id, json.dumps(embedding)))

        async with _vec_lock:
            conn = _get_vec_db()

            def _rebuild() -> None:
                conn.execute("DROP TABLE IF EXISTS memory_embeddings")
                conn.execute(VEC_TABLE_SQL.format(dimensions=config.dimensions))
                if embeddings:
                    conn.executemany(VEC_INSERT_SQL, embeddings)
                conn.execute(METADATA_SET_SQL, (_EMBEDDING_MODEL_KEY, config.model))
                conn.commit()

            await asyncio.to_thread(_rebuild)

"""Memory CLI commands."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import click

from we0_agent.cli._runtime import We0CliRuntime

if TYPE_CHECKING:
    from we0_agent.core.we0.memory.archive import ThreadArchiveService
    from we0_agent.core.we0.memory.service import MemoryEntry, MemoryService


class MemoryCliDependencies:
    @staticmethod
    def memory_service() -> type["MemoryService"]:
        from we0_agent.core.we0.memory.service import MemoryService

        return MemoryService

    @staticmethod
    def thread_archive_service() -> type["ThreadArchiveService"]:
        from we0_agent.core.we0.memory.archive import ThreadArchiveService

        return ThreadArchiveService


def _memory_ready() -> None:
    memory_service = MemoryCliDependencies.memory_service()
    if not memory_service._is_memory_enabled():
        raise click.ClickException("memory is disabled; set memory.enabled=true")
    if not memory_service.is_initialized():
        raise click.ClickException("memory service is not initialized")


def _format_memory_line(entry: "MemoryEntry", *, include_score: bool = False) -> str:
    prefix = f"{entry.id} [{entry.metadata.durability}]"
    if include_score:
        prefix = f"{prefix} score={entry.score:.3f}"
    return f"{prefix} {entry.content}"


@click.group()
def memory() -> None:
    """Manage We0 semantic memory."""


@memory.command("list")
@click.option("--project-dir", default=".", show_default=True)
@click.option("--limit", default=100, type=int, show_default=True)
@click.option("--offset", default=0, type=int, show_default=True)
@click.option("--session-id", default=None)
def memory_list(project_dir: str, limit: int, offset: int, session_id: str | None) -> None:
    """List memories for the current project."""


    async def _run() -> str:
        _memory_ready()
        memory_service = MemoryCliDependencies.memory_service()
        items = await memory_service.get_all(limit=limit, offset=offset, session_id=session_id)
        if not items:
            return "(empty)"
        return "\n".join(_format_memory_line(entry) for entry in items)

    We0CliRuntime.invoke_project(project_dir, _run)


@memory.command("show")
@click.argument("memory_id")
@click.option("--project-dir", default=".", show_default=True)
def memory_show(memory_id: str, project_dir: str) -> None:
    """Show one memory in detail."""


    async def _run() -> str:
        _memory_ready()
        memory_service = MemoryCliDependencies.memory_service()
        entry = await memory_service.get(memory_id)
        if entry is None:
            raise click.ClickException(f"memory not found: {memory_id}")
        return "\n".join([
            f"id={entry.id}",
            f"content={entry.content}",
            f"durability={entry.metadata.durability}",
            f"source={entry.metadata.source}",
            f"tags={','.join(entry.metadata.tags) if entry.metadata.tags else '(none)'}",
            f"importance={entry.metadata.importance}",
            f"access_count={entry.metadata.access_count}",
            f"last_accessed_at={entry.metadata.last_accessed_at or '(none)'}",
            f"created_at={entry.created_at}",
            f"updated_at={entry.updated_at}",
            f"metadata_json={json.dumps(entry.metadata.model_dump(), ensure_ascii=False)}",
        ])

    We0CliRuntime.invoke_project(project_dir, _run)


@memory.command("search")
@click.argument("query")
@click.option("--project-dir", default=".", show_default=True)
@click.option("--limit", default=5, type=int, show_default=True)
@click.option("--threshold", default=None, type=float)
@click.option("--session-id", default=None)
@click.option("--tag", "tags", multiple=True)
def memory_search(
        query: str,
        project_dir: str,
        limit: int,
        threshold: float | None,
        session_id: str | None,
        tags: tuple[str, ...],
) -> None:
    """Semantic search memories."""
    from we0_agent.common.settings.settings import SettingsStore


    async def _run() -> str:
        _memory_ready()
        memory_service = MemoryCliDependencies.memory_service()
        results = await memory_service.search(
            query,
            limit=limit,
            threshold=(
                threshold
                if threshold is not None
                else SettingsStore.current_profile().we0.memory.similarity_threshold
            ),
            session_id=session_id,
            tags=list(tags) if tags else None,
        )
        if not results:
            return f"No memories found for: {query}"
        return "\n".join(_format_memory_line(entry, include_score=True) for entry in results)

    We0CliRuntime.invoke_project(project_dir, _run)


@memory.command("add")
@click.argument("content")
@click.option("--project-dir", default=".", show_default=True)
@click.option(
    "--durability",
    default="permanent",
    type=click.Choice(["permanent", "temporary"], case_sensitive=False),
    show_default=True,
)
def memory_add(content: str, project_dir: str, durability: str) -> None:
    """Add a memory explicitly."""


    async def _run() -> str:
        _memory_ready()
        memory_service = MemoryCliDependencies.memory_service()
        entry = await memory_service.add(
            content.strip(),
            metadata={"source": "manual", "durability": durability.lower()},
        )
        return f"ok id={entry.id}"

    We0CliRuntime.invoke_project(project_dir, _run)


@memory.command("update")
@click.argument("memory_id")
@click.argument("content")
@click.option("--project-dir", default=".", show_default=True)
@click.option(
    "--durability",
    default=None,
    type=click.Choice(["permanent", "temporary"], case_sensitive=False),
)
def memory_update(
        memory_id: str,
        content: str,
        project_dir: str,
        durability: str | None,
) -> None:
    """Update an existing memory."""

    async def _run() -> str:
        _memory_ready()
        metadata = {"durability": durability.lower()} if durability else None
        memory_service = MemoryCliDependencies.memory_service()
        entry = await memory_service.update(memory_id, content.strip(), metadata=metadata)
        if entry is None:
            raise click.ClickException(f"memory not found: {memory_id}")
        return f"ok id={entry.id}"

    We0CliRuntime.invoke_project(project_dir, _run)


@memory.command("delete")
@click.argument("memory_id")
@click.option("--project-dir", default=".", show_default=True)
def memory_delete(memory_id: str, project_dir: str) -> None:
    """Delete one memory by ID."""

    async def _run() -> str:
        _memory_ready()
        memory_service = MemoryCliDependencies.memory_service()
        deleted = await memory_service.delete(memory_id)
        return "ok" if deleted else "missing"

    We0CliRuntime.invoke_project(project_dir, _run)


@memory.command("stats")
@click.option("--project-dir", default=".", show_default=True)
def memory_stats(project_dir: str) -> None:
    """Show memory stats for the current project."""

    async def _run() -> str:
        _memory_ready()
        memory_service = MemoryCliDependencies.memory_service()
        current_model = memory_service._load_embedding_config().model
        stored_model = await memory_service.get_stored_embedding_model()
        stats = await memory_service.get_stats()
        return We0CliRuntime.format_lines([
            ("count", stats["total"]),
            ("current_embedding_model", current_model),
            ("stored_embedding_model", stored_model or "(unset)"),
            ("embedding_model_changed", str(await memory_service.has_embedding_model_changed()).lower()),
            ("by_source", json.dumps(stats["by_source"], ensure_ascii=False)),
            ("by_session", json.dumps(stats["by_session"], ensure_ascii=False)),
        ])

    We0CliRuntime.invoke_project(project_dir, _run)


@memory.command("rebuild")
@click.option("--project-dir", default=".", show_default=True)
def memory_rebuild(project_dir: str) -> None:
    """Rebuild all memory embeddings for the current project."""

    async def _run() -> str:
        _memory_ready()
        memory_service = MemoryCliDependencies.memory_service()
        result = await memory_service.rebuild_embeddings()
        if not result.get("success"):
            raise click.ClickException(str(result.get("error") or "rebuild failed"))
        return "ok"

    We0CliRuntime.invoke_project(project_dir, _run)


@memory.command("archive")
@click.option("--project-dir", default=".", show_default=True)
def memory_archive(project_dir: str) -> None:
    """Archive all threads to markdown under threads/."""

    async def _run() -> str:
        archive_service = MemoryCliDependencies.thread_archive_service()
        archived = await archive_service.archive_all()
        return f"ok archived={archived}"

    We0CliRuntime.invoke_project(project_dir, _run)


@memory.command("grep")
@click.argument("keyword")
@click.option("--project-dir", default=".", show_default=True)
@click.option("--limit", default=20, type=int, show_default=True)
def memory_grep(keyword: str, project_dir: str, limit: int) -> None:
    """Keyword search through archived conversations."""

    async def _run() -> str:
        archive_service = MemoryCliDependencies.thread_archive_service()
        await archive_service.archive_all()
        matches = await archive_service.grep(keyword, limit=limit)
        if not matches:
            return f"No archive matches found for: {keyword}"
        return "\n".join(
            f"{match.path}:{match.line_number}: {match.line}"
            for match in matches
        )

    We0CliRuntime.invoke_project(project_dir, _run)

"""Memory CLI commands."""

from __future__ import annotations

import json

import click

from we0_agent.cli._runtime import AlmaCliRuntime


def _memory_ready() -> None:
    from we0_agent.core.memory.service import MemoryService

    if not MemoryService._is_memory_enabled():
        raise click.ClickException("memory is disabled; set memory.enabled=true")
    if not MemoryService.is_initialized():
        raise click.ClickException("memory service is not initialized")


def _format_memory_line(entry: object, *, include_score: bool = False) -> str:
    prefix = f"{entry.id} [{entry.metadata.durability}]"  # type: ignore[attr-defined]
    if include_score:
        prefix = f"{prefix} score={entry.score:.3f}"  # type: ignore[attr-defined]
    return f"{prefix} {entry.content}"  # type: ignore[attr-defined]


@click.group()
def memory() -> None:
    """Manage Alma semantic memory."""


@memory.command("list")
@click.option("--project-dir", default=".", show_default=True)
@click.option("--limit", default=100, type=int, show_default=True)
@click.option("--offset", default=0, type=int, show_default=True)
@click.option("--session-id", default=None)
def memory_list(project_dir: str, limit: int, offset: int, session_id: str | None) -> None:
    """List memories for the current project."""
    from we0_agent.core.memory.service import MemoryService

    async def _run() -> str:
        _memory_ready()
        items = await MemoryService.get_all(limit=limit, offset=offset, session_id=session_id)
        if not items:
            return "(empty)"
        return "\n".join(_format_memory_line(entry) for entry in items)

    AlmaCliRuntime.invoke_project(project_dir, _run)


@memory.command("show")
@click.argument("memory_id")
@click.option("--project-dir", default=".", show_default=True)
def memory_show(memory_id: str, project_dir: str) -> None:
    """Show one memory in detail."""
    from we0_agent.core.memory.service import MemoryService

    async def _run() -> str:
        _memory_ready()
        entry = await MemoryService.get(memory_id)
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

    AlmaCliRuntime.invoke_project(project_dir, _run)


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
    from we0_agent.core.memory.service import MemoryService

    async def _run() -> str:
        _memory_ready()
        results = await MemoryService.search(
            query,
            limit=limit,
            threshold=(
                threshold
                if threshold is not None
                else SettingsStore.current().memory.similarity_threshold
            ),
            session_id=session_id,
            tags=list(tags) if tags else None,
        )
        if not results:
            return f"No memories found for: {query}"
        return "\n".join(_format_memory_line(entry, include_score=True) for entry in results)

    AlmaCliRuntime.invoke_project(project_dir, _run)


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
    from we0_agent.core.memory.service import MemoryService

    async def _run() -> str:
        _memory_ready()
        entry = await MemoryService.add(
            content.strip(),
            metadata={"source": "manual", "durability": durability.lower()},
        )
        return f"ok id={entry.id}"

    AlmaCliRuntime.invoke_project(project_dir, _run)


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
    from we0_agent.core.memory.service import MemoryService

    async def _run() -> str:
        _memory_ready()
        metadata = {"durability": durability.lower()} if durability else None
        entry = await MemoryService.update(memory_id, content.strip(), metadata=metadata)
        if entry is None:
            raise click.ClickException(f"memory not found: {memory_id}")
        return f"ok id={entry.id}"

    AlmaCliRuntime.invoke_project(project_dir, _run)


@memory.command("delete")
@click.argument("memory_id")
@click.option("--project-dir", default=".", show_default=True)
def memory_delete(memory_id: str, project_dir: str) -> None:
    """Delete one memory by ID."""
    from we0_agent.core.memory.service import MemoryService

    async def _run() -> str:
        _memory_ready()
        deleted = await MemoryService.delete(memory_id)
        return "ok" if deleted else "missing"

    AlmaCliRuntime.invoke_project(project_dir, _run)


@memory.command("stats")
@click.option("--project-dir", default=".", show_default=True)
def memory_stats(project_dir: str) -> None:
    """Show memory stats for the current project."""
    from we0_agent.core.memory.service import MemoryService

    async def _run() -> str:
        _memory_ready()
        current_model = MemoryService._load_embedding_config().model
        stored_model = await MemoryService.get_stored_embedding_model()
        stats = await MemoryService.get_stats()
        return AlmaCliRuntime.format_lines([
            ("count", stats["total"]),
            ("current_embedding_model", current_model),
            ("stored_embedding_model", stored_model or "(unset)"),
            ("embedding_model_changed", str(await MemoryService.has_embedding_model_changed()).lower()),
            ("by_source", json.dumps(stats["by_source"], ensure_ascii=False)),
            ("by_session", json.dumps(stats["by_session"], ensure_ascii=False)),
        ])

    AlmaCliRuntime.invoke_project(project_dir, _run)


@memory.command("rebuild")
@click.option("--project-dir", default=".", show_default=True)
def memory_rebuild(project_dir: str) -> None:
    """Rebuild all memory embeddings for the current project."""
    from we0_agent.core.memory.service import MemoryService

    async def _run() -> str:
        _memory_ready()
        result = await MemoryService.rebuild_embeddings()
        if not result.get("success"):
            raise click.ClickException(str(result.get("error") or "rebuild failed"))
        return "ok"

    AlmaCliRuntime.invoke_project(project_dir, _run)


@memory.command("archive")
@click.option("--project-dir", default=".", show_default=True)
def memory_archive(project_dir: str) -> None:
    """Archive all threads to markdown under threads/."""
    from we0_agent.core.memory.archive import ThreadArchiveService

    async def _run() -> str:
        archived = await ThreadArchiveService.archive_all()
        return f"ok archived={archived}"

    AlmaCliRuntime.invoke_project(project_dir, _run)


@memory.command("grep")
@click.argument("keyword")
@click.option("--project-dir", default=".", show_default=True)
@click.option("--limit", default=20, type=int, show_default=True)
def memory_grep(keyword: str, project_dir: str, limit: int) -> None:
    """Keyword search through archived conversations."""
    from we0_agent.core.memory.archive import ThreadArchiveService

    async def _run() -> str:
        await ThreadArchiveService.archive_all()
        matches = await ThreadArchiveService.grep(keyword, limit=limit)
        if not matches:
            return f"No archive matches found for: {keyword}"
        return "\n".join(
            f"{match.path}:{match.line_number}: {match.line}"
            for match in matches
        )

    AlmaCliRuntime.invoke_project(project_dir, _run)

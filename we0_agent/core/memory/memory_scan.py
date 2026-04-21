from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict

from we0_agent.core.utils.markdown_frontmatter import MarkdownFrontmatterParser

_MAX_MEMORY_FILES = 200
_FRONTMATTER_MAX_LINES = 30
_KNOWN_MEMORY_TYPES = {"user", "feedback", "project", "reference"}


class MemoryHeader(BaseModel):
    model_config = ConfigDict(frozen=True)

    filename: str
    file_path: str
    mtime_ms: float
    description: str | None = None
    memory_type: str | None = None


class MemoryManifestScanner:
    @staticmethod
    async def scan(memory_dir: str | Path) -> list[MemoryHeader]:
        root = Path(memory_dir)
        if not root.is_dir():
            return []

        headers: list[MemoryHeader] = []
        for path in root.rglob("*.md"):
            if not path.is_file() or path.name == "MEMORY.md":
                continue
            try:
                stat = path.stat()
                raw = MemoryManifestScanner._read_frontmatter_slice(path)
                document = MarkdownFrontmatterParser.parse(raw, require_frontmatter=False, path=path)
                metadata = document.metadata
            except Exception:
                continue

            raw_type = metadata.get("type")
            memory_type = raw_type.strip() if isinstance(raw_type, str) else None
            if memory_type not in _KNOWN_MEMORY_TYPES:
                memory_type = None

            raw_description = metadata.get("description")
            description = raw_description.strip() if isinstance(raw_description, str) else None

            headers.append(MemoryHeader(
                filename=path.relative_to(root).as_posix(),
                file_path=path.as_posix(),
                mtime_ms=stat.st_mtime * 1000,
                description=description or None,
                memory_type=memory_type,
            ))

        headers.sort(key=lambda item: item.mtime_ms, reverse=True)
        return headers[:_MAX_MEMORY_FILES]

    @staticmethod
    def format_manifest(memories: list[MemoryHeader]) -> str:
        return "\n".join(
            MemoryManifestScanner._format_line(memory)
            for memory in memories
        )

    @staticmethod
    def _format_line(memory: MemoryHeader) -> str:
        tag = f"[{memory.memory_type}] " if memory.memory_type else ""
        timestamp = MemoryManifestScanner._iso_utc(memory.mtime_ms)
        if memory.description:
            return f"- {tag}{memory.filename} ({timestamp}): {memory.description}"
        return f"- {tag}{memory.filename} ({timestamp})"

    @staticmethod
    def _iso_utc(mtime_ms: float) -> str:
        from datetime import UTC, datetime

        return datetime.fromtimestamp(mtime_ms / 1000, tz=UTC).isoformat()

    @staticmethod
    def _read_frontmatter_slice(path: Path) -> str:
        lines: list[str] = []
        with path.open("r", encoding="utf-8") as handle:
            for _ in range(_FRONTMATTER_MAX_LINES):
                line = handle.readline()
                if line == "":
                    break
                lines.append(line)
        return "".join(lines)

"""Build memory mechanics and durable prefix sections.

1:1 with Claude Code's ``Vi_()`` function (binary offset ~80847700).

CC has two prompt modes (selected by ``IuH()`` / feature flag ``tengu_passport_quail``):
  - **QwK / Oh9** — user self-write mode: full save instructions (Step 1 + Step 2)
  - **lwK / nwK** — extract mode: "A background agent automatically extracts…
    You should not write to memory files yourself."

Usage::

    # Main-thread system section (mechanics only)
    section = await MemoryPromptBuilder.build(memory_dir)

    # Durable user-context prefix (MEMORY.md entrypoint content)
    prefix = await MemoryPromptBuilder.build_user_context_prefix(memory_dir)

    # Extract mode (background agent writes)
    section = await MemoryPromptBuilder.build_extract_mode(memory_dir)
"""
from __future__ import annotations

from pathlib import Path

import aiofiles

from we0_agent.core.memory.constants import (
    MEMORY_INDEX_FILE,
    MEMORY_INDEX_MAX_BYTES,
    MEMORY_INDEX_MAX_LINES,
)
from we0_agent.core.memory.memory_types import (
    BEFORE_RECOMMENDING_PROMPT,
    HOW_TO_SAVE_PROMPT,
    MEMORY_TYPES_PROMPT,
    PERSISTENCE_DISTINCTION_PROMPT,
    WHAT_NOT_TO_SAVE_PROMPT,
    WHEN_TO_ACCESS_PROMPT,
)


class MemoryPromptBuilder:
    """Assemble memory mechanics and durable entrypoint sections."""

    @staticmethod
    async def build(memory_dir: str | Path) -> str | None:
        """Return the main-thread auto-memory system section (mechanics only).

        Closer to CC main-thread ``loadMemoryPrompt()`` / ``buildMemoryLines()``:
        the system section explains memory mechanics, but does NOT inline
        ``MEMORY.md`` entrypoint content.
        """
        resolved = Path(memory_dir)
        resolved.mkdir(parents=True, exist_ok=True)

        sections = [
            "# auto memory",
            "",
            f"You have a persistent, file-based memory system at `{resolved}`.",
            "This directory already exists \u2014 write to it directly with the Write tool "
            "(do not run mkdir or check for its existence).",
            "",
            "You should build up this memory system over time so that future conversations "
            "can have a complete picture of who the user is, how they'd like to collaborate "
            "with you, what behaviors to avoid or repeat, and the context behind the work "
            "the user gives you.",
            "",
            "If the user explicitly asks you to remember something, save it immediately "
            "as whichever type fits best. If they ask you to forget something, find and "
            "remove the relevant entry.",
            "",
            MEMORY_TYPES_PROMPT,
            "",
            WHAT_NOT_TO_SAVE_PROMPT,
            "",
            HOW_TO_SAVE_PROMPT,
            "",
            WHEN_TO_ACCESS_PROMPT,
            "",
            BEFORE_RECOMMENDING_PROMPT,
            "",
            PERSISTENCE_DISTINCTION_PROMPT,
        ]

        return "\n".join(sections)

    @staticmethod
    async def build_user_context_prefix(memory_dir: str | Path) -> str | None:
        """Return the durable user-context prefix for MEMORY.md entrypoint content."""
        resolved = Path(memory_dir)
        resolved.mkdir(parents=True, exist_ok=True)
        index_path = resolved / MEMORY_INDEX_FILE
        index_content = await _read_text(index_path)
        if not index_content:
            return None
        return "\n".join([
            "<system-reminder>",
            "Persistent memory index from previous conversations.",
            f"Source: {index_path}",
            "</system-reminder>",
            "",
            f"## {MEMORY_INDEX_FILE}",
            "",
            _truncate_index(index_content),
        ])

    @staticmethod
    async def build_extract_mode(memory_dir: str | Path) -> str | None:
        """Return the extract-mode memory prompt (lwK mode — background agent writes).

        1:1 with CC's ``nwK("auto memory", memoryDir)`` / ``lwK()``.
        Tells the LLM that a background agent handles memory extraction automatically,
        so it should NOT write to memory files itself.
        """
        resolved = Path(memory_dir)
        resolved.mkdir(parents=True, exist_ok=True)

        sections = [
            "# Memory",
            "",
            f"You have a persistent, file-based memory system at `{resolved}`.",
            "",
            f"`{MEMORY_INDEX_FILE}` is loaded into your conversation context "
            f"(first {MEMORY_INDEX_MAX_LINES} lines). Use it to find relevant notes from prior sessions.",
            "",
            "A background agent automatically extracts and saves memories from this "
            "conversation. If the user asks you to remember or forget something, "
            "acknowledge it \u2014 the save happens automatically. You should not write "
            "to memory files yourself.",
            "",
            MEMORY_TYPES_PROMPT,
            "",
            WHAT_NOT_TO_SAVE_PROMPT,
            "",
            WHEN_TO_ACCESS_PROMPT,
            "",
            BEFORE_RECOMMENDING_PROMPT,
            "",
            PERSISTENCE_DISTINCTION_PROMPT,
        ]

        # Load MEMORY.md index
        index_path = resolved / MEMORY_INDEX_FILE
        index_content = await _read_text(index_path)
        sections.append("")
        sections.append(f"## {MEMORY_INDEX_FILE}")
        sections.append("")
        if index_content:
            sections.append(_truncate_index(index_content))
        else:
            sections.append(
                f"Your {MEMORY_INDEX_FILE} is currently empty. When you save new memories, they will appear here."
            )

        return "\n".join(sections)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _truncate_index(content: str) -> str:
    """Truncate MEMORY.md to fit within line/byte caps.

    1:1 with CC's truncation logic (Vi_ helper).
    """
    lines = content.split("\n")
    line_count = len(lines)
    byte_count = len(content.encode("utf-8"))

    was_line_truncated = line_count > MEMORY_INDEX_MAX_LINES
    was_byte_truncated = byte_count > MEMORY_INDEX_MAX_BYTES

    if not was_line_truncated and not was_byte_truncated:
        return content

    truncated = "\n".join(lines[:MEMORY_INDEX_MAX_LINES]) if was_line_truncated else content

    encoded = truncated.encode("utf-8")
    if len(encoded) > MEMORY_INDEX_MAX_BYTES:
        # Find last newline within the byte budget
        raw = encoded[:MEMORY_INDEX_MAX_BYTES]
        last_nl = raw.rfind(b"\n")
        truncated = raw[: last_nl if last_nl > 0 else MEMORY_INDEX_MAX_BYTES].decode(
            "utf-8", errors="ignore"
        )

    parts: list[str] = []
    if was_line_truncated:
        parts.append(f"{line_count} lines (only first {MEMORY_INDEX_MAX_LINES} loaded)")
    if was_byte_truncated:
        parts.append(f"{byte_count} bytes (only first ~{MEMORY_INDEX_MAX_BYTES // 1000}KB loaded)")

    warning = (
        f"\n> WARNING: MEMORY.md is {'; '.join(parts)}. Only part of it was loaded. "
        "Keep index entries to one line under ~200 chars; move detail into topic files."
    )
    return truncated + warning


async def _read_text(path: Path) -> str | None:
    """Read file content, returning *None* if missing or empty."""
    if not path.is_file():
        return None
    async with aiofiles.open(path, "r", encoding="utf-8") as f:
        text = (await f.read()).strip()
    return text or None

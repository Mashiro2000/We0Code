"""4-phase dream prompt for memory consolidation.

1:1 with Claude Code's dream agent prompt (binary offset ~78949000).

The dream agent is forked as a restricted session that can use
Read/Grep/Glob, read-only Bash, and Edit/Write within the memory directory.
"""
from __future__ import annotations


def build_dream_prompt(memory_dir: str, sessions_dir: str) -> str:
    """Build the user-message prompt for the dream fork-agent.

    Parameters
    ----------
    memory_dir:
        Absolute path to the memory directory (``~/.we0claw/projects/<id>/memory/``).
    sessions_dir:
        Absolute path to the sessions/transcripts directory.
    """
    return f"""\
You are performing a dream — a reflective review of your memory files.
Synthesize what you've recently learned into durable, well-organized memories
so that future sessions can orient quickly.

Memory directory: `{memory_dir}`
Session logs: `{sessions_dir}` (large JSONL files — only do targeted grep, do NOT read entire files)

## Phase 1 — Orient

- `ls` the memory directory to see existing files
- Read `MEMORY.md` to understand the current index
- Skim existing topic files to avoid creating duplicates
- If a `logs/` or `sessions/` subdirectory exists, review recent entries

## Phase 2 — Gather recent signal

Look for noteworthy new information, in priority order:

1. **Log files** (`logs/YYYY/MM/YYYY-MM-DD.md`) — append-only stream
2. **Drifted memories** — facts that contradict the current codebase
3. **Transcript search** — only grep when you suspect something is important:
   `grep -rn "<exact keyword>" {sessions_dir}/ --include="*.jsonl" | tail -50`
   Do NOT exhaustively read transcripts. Only search for things you already suspect matter.

## Phase 3 — Consolidate

For each piece worth remembering, write or update a memory file in the memory
directory top level. Follow the file format and type conventions from the
auto-memory system prompt:

- Merge new signal into existing topic files rather than creating near-duplicates
- Convert relative dates ("yesterday", "last week") to absolute dates
- Delete superseded facts — if today's investigation negates an old memory, fix it at the source

## Phase 4 — Prune and index

Update `MEMORY.md`, keeping it within 200 lines AND ~25KB.
It is an **index**, not a dump — each entry < 150 characters:
`- [Title](file.md) — one-line hook`.
Do not write memory content directly into the index.

- Remove stale/incorrect/superseded pointers
- Trim verbose entries: if an index line exceeds ~200 characters, the content belongs in a topic file
- Add pointers to important new memories
- Resolve contradictions — if two files conflict, fix the wrong one

Return a brief summary of what you consolidated, updated, or pruned.
If nothing changed, explain why."""

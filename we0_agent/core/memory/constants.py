"""Constants for the CC-style file-based memory system.

1:1 with Claude Code v2.1.87 binary constants extracted from:
  - MEMORY.md index caps: offset ~80847700 (Vi_)
  - .consolidate-lock: offset ~78737700
  - Dream thresholds: offset ~78953800 (vi1)
"""
from __future__ import annotations

# ---------------------------------------------------------------------------
# Index file
# ---------------------------------------------------------------------------

MEMORY_INDEX_FILE = "MEMORY.md"
"""Name of the always-loaded memory index file."""

MEMORY_INDEX_MAX_LINES = 200
"""Maximum number of lines loaded from MEMORY.md into system prompt."""

MEMORY_INDEX_MAX_BYTES = 25_000
"""Maximum bytes loaded from MEMORY.md into system prompt."""

# ---------------------------------------------------------------------------
# Consolidation / Dream lock
# ---------------------------------------------------------------------------

CONSOLIDATE_LOCK_FILE = ".consolidate-lock"
"""File-based lock for dream/consolidation sessions."""

CONSOLIDATE_LOCK_TIMEOUT_MS = 3_600_000
"""Lock considered stale after 1 hour (ms)."""

# ---------------------------------------------------------------------------
# Dream default thresholds (tengu_onyx_plover defaults)
# ---------------------------------------------------------------------------

DREAM_DEFAULT_MIN_HOURS = 4
"""Minimum hours since last consolidation before a dream can fire."""

DREAM_DEFAULT_MIN_SESSIONS = 3
"""Minimum new sessions since last consolidation."""

DREAM_SCAN_THROTTLE_MS = 60_000
"""Minimum interval between session-scan attempts (ms)."""

# ---------------------------------------------------------------------------
# Extract thresholds (tengu_bramble_lintel defaults)
# ---------------------------------------------------------------------------

EXTRACT_DEFAULT_TURN_THRESHOLD = 1
"""Number of assistant turns before extract fires (1 = every turn)."""

# ---------------------------------------------------------------------------
# Fork labels / query sources
# ---------------------------------------------------------------------------

EXTRACT_FORK_LABEL = "extract_memories"
EXTRACT_QUERY_SOURCE = "extract_memories"

DREAM_FORK_LABEL = "auto_dream"
DREAM_QUERY_SOURCE = "dream"

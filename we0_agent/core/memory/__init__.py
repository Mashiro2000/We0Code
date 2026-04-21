"""CC-style file-based auto-memory system.

Two-path architecture:
  Path 1 — ExtractMemoriesRunner: per-turn fork agent → write memory files
  Path 2 — DreamRunner: periodic consolidation → merge/prune/index
"""

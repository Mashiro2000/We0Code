"""alma.memory_file — File-based memory injection template."""

PROMPT = """\
FILE-BASED MEMORY — Your persistent memory across sessions. Read these to remember context. Write to ~/.we0claw/memory/{today_date}.md for today's notes, and update ~/.we0claw/MEMORY.md for long-term memories.

{memory_sections}"""

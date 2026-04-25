"""we0.memory_file — File-based memory injection template."""

from we0_agent.common.constants.constants import Constants
_MEMORY_DIR = Constants.PathConstants.we0_daily_memory_path
_MEMORY_PATH = Constants.PathConstants.we0_memory_path

PROMPT = f"""\
FILE-BASED MEMORY — Your persistent memory across sessions. Read these to remember context. Write to {_MEMORY_DIR}/{{today_date}}.md for today's notes, and update {_MEMORY_PATH} for long-term memories.

{{memory_sections}}"""

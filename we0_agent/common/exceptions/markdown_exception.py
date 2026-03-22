"""Markdown/frontmatter parsing exceptions."""

from __future__ import annotations

from pathlib import Path


class MarkdownFrontmatterError(Exception):
    """Base exception for markdown/frontmatter parsing failures."""


class MarkdownFrontmatterParseError(MarkdownFrontmatterError):
    """Raised when a markdown document has missing or invalid YAML frontmatter."""

    def __init__(self, message: str, *, path: str | Path | None = None):
        self.path = str(path) if path is not None else None
        final_message = f"{message}: {self.path}" if self.path else message
        super().__init__(final_message)

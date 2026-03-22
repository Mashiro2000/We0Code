from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import strictyaml
from pydantic import BaseModel, Field

from we0_agent.common.exceptions.markdown_exception import MarkdownFrontmatterParseError

_INT_PATTERN = re.compile(r"^[+-]?(0|[1-9][0-9]*)$")
_FLOAT_PATTERN = re.compile(
    r"^[+-]?(?:"
    r"(?:[0-9]+\.[0-9]*)"
    r"|(?:[0-9]*\.[0-9]+)"
    r"|(?:[0-9]+[eE][+-]?[0-9]+)"
    r"|(?:[0-9]+\.[0-9]*[eE][+-]?[0-9]+)"
    r"|(?:[0-9]*\.[0-9]+[eE][+-]?[0-9]+)"
    r")$"
)


class MarkdownFrontmatterDocument(BaseModel):
    metadata: dict[str, Any] = Field(default_factory=dict)
    body: str = ""


class MarkdownFrontmatterParser:
    @staticmethod
    def read(
            path: Path,
            *,
            require_frontmatter: bool = False,
    ) -> MarkdownFrontmatterDocument:
        content = path.read_text(encoding="utf-8")
        return MarkdownFrontmatterParser.parse(
            content,
            require_frontmatter=require_frontmatter,
            path=path,
        )

    @staticmethod
    def parse(
            content: str,
            *,
            require_frontmatter: bool = False,
            path: str | Path | None = None,
    ) -> MarkdownFrontmatterDocument:
        if not content.startswith("---"):
            if require_frontmatter:
                raise MarkdownFrontmatterParseError(
                    "markdown file must start with YAML frontmatter (---)",
                    path=path,
                )
            return MarkdownFrontmatterDocument(body=content.strip())

        parts = content.split("---", 2)
        if len(parts) < 3:
            raise MarkdownFrontmatterParseError(
                "markdown frontmatter not properly closed with ---",
                path=path,
            )

        frontmatter_str = parts[1]
        body = parts[2].strip()

        try:
            parsed = strictyaml.load(frontmatter_str)
        except strictyaml.YAMLError as exc:
            raise MarkdownFrontmatterParseError(
                f"invalid YAML in frontmatter: {exc}",
                path=path,
            ) from exc

        metadata = parsed.data
        if not isinstance(metadata, Mapping):
            raise MarkdownFrontmatterParseError(
                "markdown frontmatter must be a YAML mapping",
                path=path,
            )

        return MarkdownFrontmatterDocument(
            metadata=MarkdownFrontmatterParser._normalize_mapping(metadata),
            body=body,
        )

    @staticmethod
    def _normalize_mapping(value: Mapping[Any, Any]) -> dict[str, Any]:
        return {
            str(key): MarkdownFrontmatterParser._normalize_value(item)
            for key, item in value.items()
        }

    @staticmethod
    def _normalize_value(value: Any) -> Any:
        if isinstance(value, Mapping):
            return MarkdownFrontmatterParser._normalize_mapping(value)
        if isinstance(value, list):
            return [MarkdownFrontmatterParser._normalize_value(item) for item in value]
        if isinstance(value, str):
            return MarkdownFrontmatterParser._coerce_scalar(value)
        return value

    @staticmethod
    def _coerce_scalar(value: str) -> Any:
        lowered = value.lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
        if lowered in {"null", "~"}:
            return None
        if _INT_PATTERN.match(value):
            try:
                return int(value)
            except ValueError:
                return value
        if _FLOAT_PATTERN.match(value):
            try:
                return float(value)
            except ValueError:
                return value
        return value

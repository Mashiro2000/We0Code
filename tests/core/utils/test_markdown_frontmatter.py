from __future__ import annotations

import pytest

from we0_agent.common.exceptions.markdown_exception import MarkdownFrontmatterParseError
from we0_agent.core.utils.markdown_frontmatter import MarkdownFrontmatterParser


def test_markdown_frontmatter_parser_supports_optional_frontmatter() -> None:
    document = MarkdownFrontmatterParser.parse("Hello\n\nWorld")

    assert document.metadata == {}
    assert document.body == "Hello\n\nWorld"


def test_markdown_frontmatter_parser_requires_frontmatter_when_requested() -> None:
    with pytest.raises(MarkdownFrontmatterParseError, match="must start with YAML frontmatter"):
        MarkdownFrontmatterParser.parse("Hello", require_frontmatter=True)


def test_markdown_frontmatter_parser_parses_yaml_mapping_body_and_nested_values() -> None:
    document = MarkdownFrontmatterParser.parse(
        "\n".join([
            "---",
            "name: demo",
            "metadata:",
            "  owner: we0",
            "  retries: 3",
            "listValues:",
            "  - alpha",
            "  - beta",
            "---",
            "",
            "Body text",
        ])
    )

    assert document.metadata["name"] == "demo"
    assert document.metadata["metadata"] == {
        "owner": "we0",
        "retries": 3,
    }
    assert document.metadata["listValues"] == ["alpha", "beta"]
    assert document.body == "Body text"

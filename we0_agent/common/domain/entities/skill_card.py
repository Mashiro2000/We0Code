# -*- coding: utf-8 -*-
"""Agent Skills data models."""

import unicodedata
from typing import Dict, List, Optional

from pydantic import BaseModel, Field, field_validator


class SkillCard(BaseModel):
    """Properties parsed from a skill's SKILL.md frontmatter.

    Attributes:
        name: Skill name in kebab-case (required)
        description: What the skill does and when the model should use it (required)
        license: License for the skill (optional)
        compatibility: Compatibility information for the skill (optional)
        allowed_tools: Tool patterns the skill requires (optional, experimental)
        metadata: Key-value pairs for client-specific properties
        location: Path to SKILL.md file (set at runtime)
    """

    name: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Skill name in kebab-case",
    )
    description: str = Field(
        ...,
        min_length=1,
        max_length=1024,
        description="What the skill does and when to use it",
    )
    license: Optional[str] = Field(default=None, description="License for the skill")
    compatibility: Optional[str] = Field(
        default=None,
        max_length=500,
        description="Compatibility information",
    )
    allowed_tools: Optional[List[str]] = Field(
        default=None,
        serialization_alias="allowed-tools",
        description="Tool patterns the skill requires (experimental)",
    )
    metadata: Dict[str, str] = Field(
        default_factory=dict, description="Key-value pairs for client-specific properties"
    )
    location: str = Field(..., description="Path to SKILL.md file")

    @field_validator("allowed_tools", mode="before")
    @classmethod
    def validate_allowed_tools(cls, v) -> Optional[List[str]]:
        """Validate and normalize allowed_tools field.

        Supports two formats:
        1. Space-separated string: "xxx xxx xxx"
        2. List format: ["xxx", "xxx", "xxx"]

        Args:
            v: Input value (string or list)

        Returns:
            Normalized list of tool patterns, or None
        """
        if v is None:
            return None

        # If it's already a list, return as is
        if isinstance(v, list):
            return [str(item).strip() for item in v if str(item).strip()]

        # If it's a string, split by spaces
        if isinstance(v, str):
            tools = v.strip().split()
            return [tool for tool in tools if tool]

        raise ValueError(
            f"allowed_tools must be a string or list, got {type(v).__name__}"
        )

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        """Validate skill name format.

        Skill names support i18n characters (Unicode letters) plus hyphens.
        Names must be lowercase and cannot start/end with hyphens.
        """
        if not v or not v.strip():
            raise ValueError("Skill name must be a non-empty string")

        # Unicode normalization（统一编码格式）
        v = unicodedata.normalize("NFKC", v.strip())

        if v != v.lower():
            raise ValueError(f"Skill name '{v}' must be lowercase")

        if v.startswith("-") or v.endswith("-"):
            raise ValueError("Skill name cannot start or end with a hyphen")

        if "--" in v:
            raise ValueError("Skill name cannot contain consecutive hyphens")

        # 支持 Unicode 字母、连字符和下划线（国际化）
        if not all(c.isalnum() or c in ("-", "_") for c in v):
            raise ValueError(
                f"Skill name '{v}' contains invalid characters. "
                "Only letters, digits, hyphens, and underscores are allowed."
            )

        return v

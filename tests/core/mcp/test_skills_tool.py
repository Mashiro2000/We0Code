from __future__ import annotations

import asyncio

import pytest

from we0_agent.common.domain.entities.skill_card import SkillCard
from we0_agent.core.mcp.builtins.skills import skill_tool
from we0_agent.core.mcp.context import ToolContext
from we0_agent.core.skills.skills_scanner import skill_scanner


@pytest.mark.asyncio
async def test_skill_tool_formats_valid_skill_tag(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    skill_file = tmp_path / "demo" / "SKILL.md"
    skill_file.parent.mkdir(parents=True, exist_ok=True)
    skill_file.write_text(
        "---\nname: demo-skill\ndescription: Demo skill\n---\n\n# Demo\nUse it.\n",
        encoding="utf-8",
    )
    card = SkillCard(
        name="demo-skill",
        description="Demo skill",
        metadata={},
        allowed_tools=["Bash", "Read"],
        location=str(skill_file),
    )

    async def _resolve(_skill_name: str) -> SkillCard | None:
        return card

    async def _find(_skill_name: str) -> str | None:
        return str(skill_file)

    async def _list() -> list[SkillCard]:
        return [card]

    async def _tool_ask(self, *args, **kwargs) -> None:  # noqa: ARG001
        return None

    captured: dict[str, object] = {}

    async def _tool_metadata(self, title=None, metadata=None) -> None:  # noqa: ANN001
        captured["title"] = title
        captured["metadata"] = metadata

    monkeypatch.setattr(skill_scanner, "get_skills", _resolve)
    monkeypatch.setattr(skill_scanner, "find_skill_md", _find)
    monkeypatch.setattr(skill_scanner, "list_skills", _list)
    monkeypatch.setattr(ToolContext, "tool_ask", _tool_ask)
    monkeypatch.setattr(ToolContext, "tool_metadata", _tool_metadata)

    ctx = ToolContext(
        session_id="session-1",
        message_id="message-1",
        call_id="call-1",
        abort=asyncio.Event(),
        agent="alma",
    )

    result = await skill_tool(skill="demo-skill", args='--flag "value"', ctx=ctx)

    text = result.content[0].text
    assert '<skill name="demo-skill" ' in text
    assert f'location="{skill_file}"' in text
    assert 'allowed_tools="Bash,Read"' in text
    assert 'args="--flag &quot;value&quot;"' in text
    assert text.endswith("</skill>")
    assert captured["title"] == "Loaded skill: demo-skill"
    assert captured["metadata"] == {
        "requested_skill": "demo-skill",
        "resolved_skill": "demo-skill",
    }

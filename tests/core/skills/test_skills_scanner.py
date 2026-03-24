from __future__ import annotations

from we0_agent.common.domain.entities.skill_card import SkillCard
from we0_agent.core.skills.skills_scanner import SkillScanner


def _skill(*, name: str, description: str) -> SkillCard:
    return SkillCard(
        name=name,
        description=description,
        metadata={},
        location=f"/tmp/{name}/SKILL.md",
    )


def test_skill_scanner_system_reminder_uses_name_only() -> None:
    scanner = SkillScanner()
    scanner.skills = [
        _skill(name="memory-management", description="Manage memories"),
        _skill(name="browser", description="Use browser"),
    ]

    reminder = scanner.to_system_reminder()

    assert reminder is not None
    assert "- memory-management: Manage memories" in reminder
    assert "- browser: Use browser" in reminder


async def test_skill_scanner_resolves_skill_by_name_and_slash() -> None:
    scanner = SkillScanner()
    scanner.skills = [
        _skill(name="memory-management", description="Manage memories"),
    ]

    by_name = await scanner.resolve_skill("memory-management")
    by_slash = await scanner.resolve_skill("/memory-management")

    assert by_name is not None and by_name.name == "memory-management"
    assert by_slash is not None and by_slash.name == "memory-management"

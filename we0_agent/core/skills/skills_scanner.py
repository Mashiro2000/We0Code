from pathlib import Path
from typing import List
from typing import Optional

import aiofiles
from loguru import logger

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.skill_card import SkillCard
from we0_agent.core.project.instance import Instance
from we0_agent.core.utils.markdown_frontmatter import MarkdownFrontmatterParser


class SkillScanner:
    def __init__(self):
        self.skills: List[SkillCard] = []

    @staticmethod
    def normalize_skill_query(skill_name: str) -> str:
        """Normalize one model-supplied skill token into lookup form."""
        token = str(skill_name or "").strip()
        while token.startswith("/"):
            token = token[1:]
        return token.strip()

    async def resolve_skill(self, skill_name: str) -> Optional[SkillCard]:
        """Resolve one skill by name."""
        query = self.normalize_skill_query(skill_name)
        if not query:
            return None

        available = await self.list_skills()
        for skill in available:
            if skill.name == query or skill.name.lower() == query.lower():
                return skill
        return None

    async def find_skill_md(self, skill_name: str) -> Optional[str]:
        """Find one skill file by name."""
        try:
            skill = await self.resolve_skill(skill_name)
            if skill is None:
                return None
            path = Path(skill.location)
            return str(path) if path.is_file() else None
        except Exception as e:
            logger.warning(f"⚠️ Error finding skill: {type(e).__name__}: {e}")
            return None

    def to_system_reminder(self) -> Optional[str]:
        """Generate a system-reminder string for skill descriptions injection.

        Returns the skill list in Claude Code style, or None if no skills exist.

        Example:
            The following skills are available for use with the Skill tool:

            - pdf-reader: Read and extract text from PDF files
            - commit: Create git commits with conventional format
        """
        if not self.skills:
            return None

        lines = ["The following skills are available for use with the Skill tool:\n"]
        for skill in self.skills:
            lines.append(f"- {skill.name}: {skill.description}")

        return "\n".join(lines)

    @staticmethod
    def skill_dirs() -> List[Path]:
        try:
            cwd = Instance.worktree()
        except LookupError:
            cwd = None

        return [
            path
            for path in Constants.PathConstants.layered_extension_paths("skills", cwd=cwd)
            if path.exists()
        ]

    async def _scan_dir(self, skills_path: Path) -> List[SkillCard]:
        """扫描单个 skills 目录"""
        results: List[SkillCard] = []
        if not skills_path.exists():
            return results

        for skill_dir in skills_path.iterdir():
            if not skill_dir.is_dir():
                continue

            for filename in ["SKILL.md", "skill.md"]:
                skill_md_path = skill_dir / filename
                if skill_md_path.is_file():
                    try:
                        async with aiofiles.open(skill_md_path, 'r', encoding='utf-8') as f:
                            content = await f.read()
                        document = MarkdownFrontmatterParser.parse(content, require_frontmatter=True)
                        metadata = dict(document.metadata)
                        if "metadata" in metadata and isinstance(metadata["metadata"], dict):
                            metadata["metadata"] = {str(k): str(v) for k, v in metadata["metadata"].items()}
                        name = metadata.get("name")
                        description = metadata.get("description")
                        if not isinstance(name, str) or not isinstance(description, str):
                            raise ValueError(f"Skill metadata missing required fields in {skill_md_path}")
                        skill = SkillCard(
                            name=name,
                            description=description,
                            license=metadata.get("license"),
                            compatibility=metadata.get("compatibility"),
                            allowed_tools=metadata.get("allowed-tools"),
                            metadata=metadata.get("metadata", {}),
                            location=str(skill_md_path),
                        )
                        results.append(skill)
                    except Exception as e:
                        logger.warning(f"Failed to parse {skill_md_path}: {e}")
                    break

        return results

    async def scan(self) -> List[SkillCard]:
        """Scan all skills directories and refresh the skill list.

        Scans both global (~/.we0claw/skills) and project-level (<project>/.we0claw/skills).
        Project-level skills override global ones with the same name.
        """
        new_skills: List[SkillCard] = []
        seen_names: set = set()

        # 项目级优先（后扫描的覆盖先扫描的）
        for skills_dir in reversed(self.skill_dirs()):
            for skill in await self._scan_dir(skills_dir):
                if skill.name not in seen_names:
                    new_skills.append(skill)
                    seen_names.add(skill.name)

        self.skills = new_skills
        return self.skills

    async def list_skills(self) -> List[SkillCard]:
        """列出本地所有 skills 的元数据."""
        if self.skills:
            return self.skills
        return await self.scan()

    async def get_skills(self, skill_name: str) -> Optional[SkillCard]:
        return await self.resolve_skill(skill_name)


skill_scanner = SkillScanner()

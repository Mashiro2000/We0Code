"""Initialize assistant state under ``~/.agents``.

Legacy ``~/.config/alma`` content is migrated forward non-destructively.
"""
import shutil
from pathlib import Path

from loguru import logger

from we0_agent.common.constants.constants import Constants


class AlmaConfigInitializer:
    """Create and migrate the shared assistant config tree."""

    CONFIG_DIR = Path(Constants.PathConstants.AlmaConfigPath)
    LEGACY_CONFIG_DIR = Path(Constants.PathConstants.Home) / ".config" / "alma"
    TEMPLATES_DIR = Path(Constants.PathConstants.ResourcesPath) / "alma"
    REQUIRED_DIRS = (
        "emotions/context",
        "memory",
        "travels",
        "people",
        "groups",
        "chats",
        "selfies",
        "reports",
        "missions/comms",
        "skills",
        "plugins",
    )
    TEMPLATE_FILES = (
        "SOUL.md",
        "USER.md",
        "MEMORY.md",
        "HEARTBEAT.md",
        "emotions/base.md",
        "skills/self-reflection/SKILL.md",
    )
    MIGRATION_PATHS = (
        "SOUL.md",
        "USER.md",
        "MEMORY.md",
        "HEARTBEAT.md",
        "fatigue.json",
        "emotions",
        "memory",
        "travels",
        "people",
        "groups",
        "chats",
        "selfies",
        "reports",
        "missions",
        "skills",
        "plugins",
    )

    @classmethod
    def ensure(cls) -> None:
        """Ensure the ``~/.agents`` tree exists and is backfilled."""
        for path in cls.required_dirs():
            path.mkdir(parents=True, exist_ok=True)

        cls._migrate_legacy_tree()
        cls._copy_template_files()
        logger.debug("[AlmaInit] config directory ready: {}", cls.CONFIG_DIR)

    @classmethod
    def required_dirs(cls) -> tuple[Path, ...]:
        return tuple(cls._config_path(rel_path) for rel_path in cls.REQUIRED_DIRS)

    @classmethod
    def _migrate_legacy_tree(cls) -> None:
        if cls.LEGACY_CONFIG_DIR == cls.CONFIG_DIR or not cls.LEGACY_CONFIG_DIR.exists():
            return

        for rel_path in cls.MIGRATION_PATHS:
            source = cls.LEGACY_CONFIG_DIR / rel_path
            target = cls._config_path(rel_path)
            cls._copy_missing(source, target)

    @classmethod
    def _copy_template_files(cls) -> None:
        for rel_path in cls.TEMPLATE_FILES:
            source = cls.TEMPLATES_DIR / rel_path
            target = cls._config_path(rel_path)
            if target.exists():
                continue
            if not source.exists():
                logger.debug("[AlmaInit] template not found: {}", source)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            logger.info("[AlmaInit] created {}", target)

    @classmethod
    def _copy_missing(cls, source: Path, target: Path) -> None:
        if not source.exists():
            return
        if source.is_file():
            if target.exists():
                return
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            logger.info("[AlmaInit] migrated {}", target)
            return

        target.mkdir(parents=True, exist_ok=True)
        for child in source.iterdir():
            cls._copy_missing(child, target / child.name)

    @classmethod
    def _config_path(cls, rel_path: str) -> Path:
        return cls.CONFIG_DIR / rel_path


def ensure_alma_config() -> None:
    """Backward-compatible wrapper for Alma config initialization."""
    AlmaConfigInitializer.ensure()

"""Initialize assistant state under ``~/.we0claw/alma``."""
import shutil
from pathlib import Path
from typing import ClassVar

from loguru import logger

from we0_agent.common.constants.constants import Constants


class AlmaConfigInitializer:
    """Create and migrate the Alma data tree plus global extension scaffolds."""

    CONFIG_DIR: ClassVar[Path | None] = None
    LEGACY_CONFIG_DIRS: ClassVar[tuple[Path, ...] | None] = None
    TEMPLATES_DIR: ClassVar[Path | None] = None
    ALMA_REQUIRED_DIRS = (
        "emotions/context",
        "memory",
        "travels",
        "people",
        "groups",
        "chats",
        "selfies",
        "reports",
        "missions/comms",
    )
    GLOBAL_REQUIRED_DIRS = (
        "skills",
        "commands",
        "agents",
        "plugins",
    )
    ALMA_TEMPLATE_FILES = (
        "SOUL.md",
        "USER.md",
        "MEMORY.md",
        "HEARTBEAT.md",
        "emotions/base.md",
    )
    GLOBAL_TEMPLATE_FILES = (
        "skills/self-reflection/SKILL.md",
        "commands/README.md",
        "agents/README.md",
    )
    ALMA_MIGRATION_PATHS = (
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
    )
    GLOBAL_MIGRATION_PATHS = (
        "settings.json",
        "skills",
        "commands",
        "agents",
        "plugins",
    )

    @classmethod
    def ensure(cls) -> None:
        """Ensure Alma data and global extension directories exist and are backfilled."""
        for path in cls.required_dirs():
            path.mkdir(parents=True, exist_ok=True)

        cls._migrate_legacy_tree()
        cls._ensure_user_settings_file()
        cls._copy_template_files()
        logger.debug("[AlmaInit] config directory ready: {}", cls._config_dir())

    @classmethod
    def required_dirs(cls) -> tuple[Path, ...]:
        return (
            *(cls._config_path(rel_path) for rel_path in cls.ALMA_REQUIRED_DIRS),
            *(cls._we0claw_path(rel_path) for rel_path in cls.GLOBAL_REQUIRED_DIRS),
        )

    @classmethod
    def _migrate_legacy_tree(cls) -> None:
        config_dir = cls._config_dir()
        for legacy_dir in cls._legacy_config_dirs():
            if legacy_dir == config_dir or not legacy_dir.exists():
                continue

            for rel_path in cls.ALMA_MIGRATION_PATHS:
                source = legacy_dir / rel_path
                target = cls._config_path(rel_path)
                cls._copy_missing(source, target)
            for rel_path in cls.GLOBAL_MIGRATION_PATHS:
                source = legacy_dir / rel_path
                target = cls._we0claw_path(rel_path)
                cls._copy_missing(source, target)

    @classmethod
    def _copy_template_files(cls) -> None:
        templates_dir = cls._templates_dir()
        for rel_path in cls.ALMA_TEMPLATE_FILES:
            source = templates_dir / rel_path
            target = cls._config_path(rel_path)
            if target.exists():
                continue
            if not source.exists():
                logger.debug("[AlmaInit] template not found: {}", source)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            logger.info("[AlmaInit] created {}", target)
        for rel_path in cls.GLOBAL_TEMPLATE_FILES:
            source = templates_dir / rel_path
            target = cls._we0claw_path(rel_path)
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
    def _ensure_user_settings_file(cls) -> None:
        from we0_agent.common.settings.settings import SettingsStore

        path = SettingsStore.ensure_settings_file()
        logger.debug("[AlmaInit] user settings ready: {}", path)

    @classmethod
    def _config_path(cls, rel_path: str) -> Path:
        return cls._config_dir() / rel_path

    @classmethod
    def _we0claw_path(cls, rel_path: str) -> Path:
        return cls._config_dir().parent / rel_path

    @classmethod
    def _config_dir(cls) -> Path:
        if cls.CONFIG_DIR is not None:
            return cls.CONFIG_DIR
        return Path(Constants.PathConstants.AlmaConfigPath)

    @classmethod
    def _legacy_config_dirs(cls) -> tuple[Path, ...]:
        if cls.LEGACY_CONFIG_DIRS is not None:
            return cls.LEGACY_CONFIG_DIRS
        return (
            Path(Constants.PathConstants.Home) / ".config" / "alma",
        )

    @classmethod
    def _templates_dir(cls) -> Path:
        if cls.TEMPLATES_DIR is not None:
            return cls.TEMPLATES_DIR
        return Path(Constants.PathConstants.ResourcesPath) / "alma"


def ensure_alma_config() -> None:
    """Backward-compatible wrapper for Alma config initialization."""
    AlmaConfigInitializer.ensure()

"""Initialize assistant state under the we0 namespace root."""
import shutil
from pathlib import Path
from typing import ClassVar

from loguru import logger

from we0_agent.common.constants.constants import Constants


class We0ConfigInitializer:
    """Create and migrate the we0 data tree plus global extension scaffolds."""

    CONFIG_DIR: ClassVar[Path | None] = None
    LEGACY_CONFIG_DIRS: ClassVar[tuple[Path, ...] | None] = None
    TEMPLATES_DIR: ClassVar[Path | None] = None
    GLOBAL_TEMPLATE_ROOTS: ClassVar[frozenset[str]] = frozenset({
        "agents",
        "commands",
        "plugins",
    })
    IGNORED_TEMPLATE_ROOTS: ClassVar[frozenset[str]] = frozenset({
        "__pycache__",
    })
    WE0_REQUIRED_DIRS = (
        "cron",
        "emotions/context",
        "memory",
        "travels",
        "people",
        "groups",
        "chats",
        "selfies",
        "selfies/canonical",
        "skills",
        "reports",
        "missions/comms",
        "im/telegram/media",
    )
    GLOBAL_REQUIRED_DIRS = (
        "skills",
        "commands",
        "agents",
        "plugins",
    )
    WE0_MIGRATION_PATHS = (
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
        """Ensure we0 data and global extension directories exist and are backfilled."""
        for path in cls.required_dirs():
            path.mkdir(parents=True, exist_ok=True)

        cls._migrate_legacy_tree()
        cls._ensure_user_settings_file()
        cls._copy_template_files()
        logger.debug("[We0Init] config directory ready: {}", cls._config_dir())

    @classmethod
    def required_dirs(cls) -> tuple[Path, ...]:
        return (
            *(cls._config_path(rel_path) for rel_path in cls.WE0_REQUIRED_DIRS),
            *(cls._we0claw_path(rel_path) for rel_path in cls.GLOBAL_REQUIRED_DIRS),
        )

    @classmethod
    def _migrate_legacy_tree(cls) -> None:
        config_dir = cls._config_dir()
        for legacy_dir in cls._legacy_config_dirs():
            if legacy_dir == config_dir or not legacy_dir.exists():
                continue

            for rel_path in cls.WE0_MIGRATION_PATHS:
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
        if not templates_dir.exists():
            logger.debug("[We0Init] templates directory not found: {}", templates_dir)
            return

        for source in sorted(templates_dir.iterdir(), key=lambda path: path.name.casefold()):
            if cls._should_skip_template_root(source):
                continue
            cls._copy_missing(
                source,
                cls._template_target_for(source),
                action="created",
            )

    @classmethod
    def _copy_missing(
            cls,
            source: Path,
            target: Path,
            *,
            action: str = "migrated",
    ) -> None:
        if not source.exists():
            return
        if source.is_file():
            if target.exists():
                return
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            logger.info("[We0Init] {} {}", action, target)
            return

        target.mkdir(parents=True, exist_ok=True)
        for child in source.iterdir():
            cls._copy_missing(child, target / child.name, action=action)

    @classmethod
    def _should_skip_template_root(cls, source: Path) -> bool:
        return source.name.startswith(".") or source.name in cls.IGNORED_TEMPLATE_ROOTS

    @classmethod
    def _template_target_for(cls, source: Path) -> Path:
        if source.name in cls.GLOBAL_TEMPLATE_ROOTS:
            return cls._we0claw_path(source.name)
        return cls._config_path(source.name)

    @classmethod
    def _ensure_user_settings_file(cls) -> None:
        from we0_agent.common.settings.settings import SettingsStore

        path = SettingsStore.ensure_settings_file()
        logger.debug("[We0Init] user settings ready: {}", path)

    @classmethod
    def _config_path(cls, rel_path: str) -> Path:
        return cls._config_dir() / rel_path

    @classmethod
    def _we0claw_path(cls, rel_path: str) -> Path:
        return Path(Constants.PathConstants.We0clawDir) / rel_path

    @classmethod
    def _config_dir(cls) -> Path:
        if cls.CONFIG_DIR is not None:
            return cls.CONFIG_DIR
        return Path(Constants.PathConstants.We0ConfigPath)

    @classmethod
    def _legacy_config_dirs(cls) -> tuple[Path, ...]:
        if cls.LEGACY_CONFIG_DIRS is not None:
            return cls.LEGACY_CONFIG_DIRS
        return (
            Path(Constants.PathConstants.Home) / ".config" / "we0",
        )

    @classmethod
    def _templates_dir(cls) -> Path:
        if cls.TEMPLATES_DIR is not None:
            return cls.TEMPLATES_DIR
        return Path(Constants.PathConstants.ResourcesPath) / Constants.PathConstants.We0ResourcesDirName


def ensure_we0_config() -> None:
    """Initialize the We0 we0 config tree."""
    We0ConfigInitializer.ensure()

from __future__ import annotations

import os
import re
from contextvars import ContextVar


class We0ProfileContext:
    """Resolve the active companion profile for this process/context."""

    ENV_VAR = "WE0_PROFILE"
    DEFAULT_PROFILE = "main"
    _VALID_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    _active_profile: ContextVar[str | None] = ContextVar("we0_active_profile", default=None)

    @classmethod
    def normalize(cls, profile: str | None) -> str:
        value = (profile or "").strip()
        if not value:
            return cls.DEFAULT_PROFILE
        if not cls._VALID_NAME.fullmatch(value):
            raise ValueError(
                "profile must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
            )
        return value

    @classmethod
    def get(cls) -> str:
        explicit = cls._active_profile.get()
        if explicit is not None:
            return explicit
        return cls.normalize(os.environ.get(cls.ENV_VAR))

    @classmethod
    def set(cls, profile: str | None) -> str:
        normalized = cls.normalize(profile)
        cls._active_profile.set(normalized)
        os.environ[cls.ENV_VAR] = normalized
        return normalized

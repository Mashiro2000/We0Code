from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from we0_agent.common.constants.constants import Constants


class TelegramPollingLockOwner(BaseModel):
    model_config = ConfigDict()

    pid: int
    profile: str
    token_hash: str
    acquired_at: int


class TelegramPollingLock:
    def __init__(self, *, bot_token: str, profile: str) -> None:
        self._profile = str(profile).strip() or "main"
        self._token_hash = self._build_token_hash(bot_token)
        self._path = self._lock_root() / f"{self._token_hash}.lock"
        self._owner: TelegramPollingLockOwner | None = None

    @property
    def path(self) -> Path:
        return self._path

    @classmethod
    def active_owners(
            cls,
            *,
            profile: str | None = None,
    ) -> list[TelegramPollingLockOwner]:
        root = cls._lock_root()
        if not root.exists():
            return []

        normalized_profile = (str(profile).strip() or None) if profile is not None else None
        owners: list[TelegramPollingLockOwner] = []
        for path in sorted(root.glob("*.lock"), key=lambda item: item.name.casefold()):
            owner = cls._read_owner_file(path)
            if owner is None:
                continue
            if not cls._is_pid_alive(owner.pid):
                continue
            if normalized_profile is not None and owner.profile != normalized_profile:
                continue
            owners.append(owner)
        return owners

    @classmethod
    def cleanup_stale(
            cls,
            *,
            profile: str | None = None,
    ) -> list[Path]:
        removed: list[Path] = []
        for path, owner in cls._iter_owner_files():
            if owner is None:
                path.unlink(missing_ok=True)
                removed.append(path)
                continue
            if profile is not None and owner.profile != str(profile).strip():
                continue
            if cls._is_pid_alive(owner.pid):
                continue
            path.unlink(missing_ok=True)
            removed.append(path)
        return removed

    def acquire(self) -> TelegramPollingLockOwner | None:
        current = self._read_owner()
        if current is not None and self._is_pid_alive(current.pid):
            return current

        owner = TelegramPollingLockOwner(
            pid=os.getpid(),
            profile=self._profile,
            token_hash=self._token_hash,
            acquired_at=int(time.time()),
        )
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(owner.model_dump_json(indent=2) + "\n", encoding="utf-8")

        readback = self._read_owner()
        if readback is None:
            return TelegramPollingLockOwner(
                pid=-1,
                profile=self._profile,
                token_hash=self._token_hash,
                acquired_at=owner.acquired_at,
            )
        if readback.pid != owner.pid or readback.acquired_at != owner.acquired_at:
            return readback

        self._owner = owner
        return None

    def release(self) -> None:
        if self._owner is None:
            return

        current = self._read_owner()
        if current is None:
            self._owner = None
            return
        if current.pid != self._owner.pid or current.acquired_at != self._owner.acquired_at:
            self._owner = None
            return
        self._path.unlink(missing_ok=True)
        self._owner = None

    def _read_owner(self) -> TelegramPollingLockOwner | None:
        return self._read_owner_file(self._path)

    @classmethod
    def _iter_owner_files(cls) -> list[tuple[Path, TelegramPollingLockOwner | None]]:
        root = cls._lock_root()
        if not root.exists():
            return []
        return [
            (path, cls._read_owner_file(path))
            for path in sorted(root.glob("*.lock"), key=lambda item: item.name.casefold())
        ]

    @staticmethod
    def _read_owner_file(path: Path) -> TelegramPollingLockOwner | None:
        try:
            raw = path.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        if not raw:
            return None
        try:
            return TelegramPollingLockOwner.model_validate_json(raw)
        except Exception:
            return None

    @staticmethod
    def _build_token_hash(bot_token: str) -> str:
        normalized = str(bot_token or "").strip()
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _is_pid_alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
            return True
        except (OSError, PermissionError):
            return False

    @staticmethod
    def _lock_root() -> Path:
        return Path(Constants.PathConstants.We0clawDir) / "telegram-locks"

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Dict, List

from we0_agent.common.constants.constants import Constants
from we0_agent.core.im.models import IMConversationBinding
from we0_agent.core.path_resolver.project_paths import ProjectPathResolver

_STORE_LOCK = asyncio.Lock()


class IMBindingStore:
    """Global IM conversation binding store.

    Bindings live outside per-project databases because project routing must be
    resolved before entering an Instance context.
    """

    @classmethod
    def _base_dir(cls) -> Path:
        return ProjectPathResolver.im_dir(Constants.PathConstants.We0clawDir)

    @classmethod
    def _path(cls) -> Path:
        return ProjectPathResolver.im_bindings_path(Constants.PathConstants.We0clawDir)

    @classmethod
    def _read_sync(cls) -> Dict[str, dict]:
        path = cls._path()
        if not path.exists():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}

    @classmethod
    def _write_sync(cls, payload: Dict[str, dict]) -> None:
        path = cls._path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    @classmethod
    async def list(cls) -> List[IMConversationBinding]:
        async with _STORE_LOCK:
            raw = await asyncio.to_thread(cls._read_sync)
        items: List[IMConversationBinding] = []
        for value in raw.values():
            try:
                items.append(IMConversationBinding.model_validate(value))
            except Exception:
                continue
        return items

    @classmethod
    async def get(cls, conversation_key: str) -> IMConversationBinding | None:
        async with _STORE_LOCK:
            raw = await asyncio.to_thread(cls._read_sync)
        value = raw.get(conversation_key)
        if value is None:
            return None
        try:
            return IMConversationBinding.model_validate(value)
        except Exception:
            return None

    @classmethod
    async def upsert(cls, binding: IMConversationBinding) -> IMConversationBinding:
        async with _STORE_LOCK:
            raw = await asyncio.to_thread(cls._read_sync)
            raw[binding.conversation_key] = binding.model_dump(mode="json")
            await asyncio.to_thread(cls._write_sync, raw)
        return binding

    @classmethod
    async def delete(cls, conversation_key: str) -> None:
        async with _STORE_LOCK:
            raw = await asyncio.to_thread(cls._read_sync)
            if conversation_key in raw:
                raw.pop(conversation_key, None)
                await asyncio.to_thread(cls._write_sync, raw)

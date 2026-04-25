from __future__ import annotations

import asyncio
import base64
import json
import time
import uuid
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.provider.shared_config import ProviderRuntimeStore


class MusicArtifact(BaseModel):
    model_config = ConfigDict()

    path: str
    manifest_path: str
    prompt: str
    effective_prompt: str
    lyrics: str | None = None
    duration_seconds: int
    instrumental: bool = False
    created_at: str
    provider_id: str
    provider_family: str
    model_id: str
    lyrics_preview: tuple[str, ...] = ()


class MusicModelDescriptor(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider_id: str
    provider_family: str
    model_id: str
    api_key: str | None = Field(default=None, exclude=True)
    api_base: str | None = None

    @property
    def selector(self) -> str:
        return f"{self.provider_id}:{self.model_id}"


class MusicModelCatalog:
    _SUPPORTED_MODELS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("lyria-3-clip-preview", "clip"),
        ("lyria-3-pro-preview", "pro"),
    )

    @classmethod
    def list_models(cls) -> list[MusicModelDescriptor]:
        providers = ProviderRuntimeStore.load() or {}
        gemini = providers.get("gemini")
        if gemini is None or not gemini.enabled or not gemini.api_key:
            return []
        return [
            MusicModelDescriptor(
                provider_id=gemini.id,
                provider_family=gemini.family,
                model_id=model_id,
                api_key=gemini.api_key,
                api_base=gemini.base_url,
            )
            for model_id, _kind in cls._SUPPORTED_MODELS
        ]

    @classmethod
    def resolve(cls, *, selector: str | None = None, duration_seconds: int = 60, has_lyrics: bool = False) -> MusicModelDescriptor:
        models = cls.list_models()
        if not models:
            raise ValueError("no enabled Gemini music models available; enable the gemini provider with an API key first")

        normalized = str(selector or "").strip().lower()
        if normalized:
            for item in models:
                if normalized in {item.model_id.lower(), item.selector.lower(), "clip" if "clip" in item.model_id else "pro"}:
                    return item
            raise ValueError(f"music model not found or disabled: {selector}")

        if duration_seconds <= 30 and not has_lyrics:
            for item in models:
                if "clip" in item.model_id:
                    return item
        for item in models:
            if "pro" in item.model_id:
                return item
        return models[0]


class We0MusicService:
    _MIN_DURATION = 10
    _MAX_DURATION = 180
    _NO_AUDIO_MAX_ATTEMPTS = 2

    @classmethod
    def output_dir(cls) -> Path:
        return Path(Constants.PathConstants.we0_music_path)

    @classmethod
    def format_model_list(cls) -> str:
        models = MusicModelCatalog.list_models()
        if not models:
            return "No enabled Gemini music-generation models available."
        return "\n".join(
            f"{'*' if idx == 0 else '-'} {item.selector}"
            for idx, item in enumerate(models)
        )

    @classmethod
    async def generate(
        cls,
        prompt: str,
        *,
        lyrics: str | None = None,
        duration_seconds: int = 60,
        instrumental: bool = False,
        model_selector: str | None = None,
    ) -> MusicArtifact:
        normalized_prompt = str(prompt or "").strip()
        if not normalized_prompt:
            raise ValueError("music prompt cannot be empty")
        normalized_lyrics = str(lyrics or "").strip() or None
        duration = max(cls._MIN_DURATION, min(cls._MAX_DURATION, int(duration_seconds or 60)))
        descriptor = MusicModelCatalog.resolve(
            selector=model_selector,
            duration_seconds=duration,
            has_lyrics=bool(normalized_lyrics),
        )
        if not descriptor.api_key:
            raise ValueError(f"provider '{descriptor.provider_id}' has no API key configured")

        effective_prompt = cls._build_effective_prompt(
            prompt=normalized_prompt,
            lyrics=normalized_lyrics,
            duration_seconds=duration,
            instrumental=instrumental,
            model_id=descriptor.model_id,
        )
        audio_bytes, lyrics_preview = await cls._generate_sync_via_thread(
            descriptor=descriptor,
            effective_prompt=effective_prompt,
        )
        return await cls._write_artifact(
            descriptor=descriptor,
            prompt=normalized_prompt,
            effective_prompt=effective_prompt,
            lyrics=normalized_lyrics,
            duration_seconds=duration,
            instrumental=instrumental,
            audio_bytes=audio_bytes,
            lyrics_preview=lyrics_preview,
        )

    @classmethod
    async def _generate_sync_via_thread(
        cls,
        *,
        descriptor: MusicModelDescriptor,
        effective_prompt: str,
    ) -> tuple[bytes, tuple[str, ...]]:
        attempt = 1
        while True:
            try:
                return await asyncio.to_thread(
                    cls._run_generation_sync,
                    descriptor,
                    effective_prompt,
                )
            except RuntimeError as exc:
                if not cls._should_retry_no_audio(exc=exc, attempt=attempt):
                    raise
                attempt += 1

    @classmethod
    def _run_generation_sync(
        cls,
        descriptor: MusicModelDescriptor,
        effective_prompt: str,
    ) -> tuple[bytes, tuple[str, ...]]:
        genai = _require_google_genai()
        types = genai.types
        client = genai.Client(
            api_key=descriptor.api_key,
            http_options=types.HttpOptions(base_url=descriptor.api_base) if descriptor.api_base else None,
        )
        response = client.models.generate_content(
            model=descriptor.model_id,
            contents=effective_prompt,
            config=types.GenerateContentConfig(
                response_modalities=["AUDIO", "TEXT"],
            ),
        )
        return cls._parse_generation_response(response)

    @classmethod
    def _parse_generation_response(cls, response: Any) -> tuple[bytes, tuple[str, ...]]:
        lyrics: list[str] = []
        audio_bytes: bytes | None = None

        parts = getattr(response, "parts", None)
        if not parts:
            candidates = getattr(response, "candidates", None) or []
            if candidates:
                content = getattr(candidates[0], "content", None)
                parts = getattr(content, "parts", None)

        for part in parts or []:
            text = getattr(part, "text", None)
            if isinstance(text, str) and text.strip():
                lyrics.append(text.strip())
                continue
            inline = getattr(part, "inline_data", None) or getattr(part, "inlineData", None)
            if inline is None:
                continue
            data = getattr(inline, "data", None)
            if isinstance(data, bytes):
                audio_bytes = data
                continue
            if isinstance(data, str) and data.strip():
                audio_bytes = base64.b64decode(data)

        if audio_bytes is None:
            raise RuntimeError("Gemini Lyria did not return audio data")
        return audio_bytes, tuple(lyrics)

    @classmethod
    def _should_retry_no_audio(cls, *, exc: RuntimeError, attempt: int) -> bool:
        return (
            "Gemini Lyria did not return audio data" in str(exc)
            and attempt < cls._NO_AUDIO_MAX_ATTEMPTS
        )

    @classmethod
    async def _write_artifact(
        cls,
        *,
        descriptor: MusicModelDescriptor,
        prompt: str,
        effective_prompt: str,
        lyrics: str | None,
        duration_seconds: int,
        instrumental: bool,
        audio_bytes: bytes,
        lyrics_preview: tuple[str, ...],
    ) -> MusicArtifact:
        output_dir = cls.output_dir()
        output_dir.mkdir(parents=True, exist_ok=True)
        created_at = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        stem = f"song-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
        suffix = ".mp3"
        audio_path = output_dir / f"{stem}{suffix}"
        manifest_path = output_dir / f"{stem}{suffix}.json"
        audio_path.write_bytes(audio_bytes)
        manifest_path.write_text(
            json.dumps(
                {
                    "prompt": prompt,
                    "effective_prompt": effective_prompt,
                    "lyrics": lyrics,
                    "duration_seconds": duration_seconds,
                    "instrumental": instrumental,
                    "created_at": created_at,
                    "provider_id": descriptor.provider_id,
                    "provider_family": descriptor.provider_family,
                    "model_id": descriptor.model_id,
                    "lyrics_preview": list(lyrics_preview),
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        return MusicArtifact(
            path=audio_path.as_posix(),
            manifest_path=manifest_path.as_posix(),
            prompt=prompt,
            effective_prompt=effective_prompt,
            lyrics=lyrics,
            duration_seconds=duration_seconds,
            instrumental=instrumental,
            created_at=created_at,
            provider_id=descriptor.provider_id,
            provider_family=descriptor.provider_family,
            model_id=descriptor.model_id,
            lyrics_preview=lyrics_preview,
        )

    @classmethod
    def _build_effective_prompt(
        cls,
        *,
        prompt: str,
        lyrics: str | None,
        duration_seconds: int,
        instrumental: bool,
        model_id: str,
    ) -> str:
        lines: list[str] = []
        if "clip" in model_id:
            lines.append(f"Create a 30-second music clip.")
        else:
            lines.append(f"Create a {duration_seconds}-second full song.")
        lines.append(prompt.strip())
        if instrumental:
            lines.append("Instrumental only, no vocals.")
        if lyrics:
            lines.append("Use the following lyrics exactly as the lyrical backbone when possible:")
            lines.append(lyrics)
        return "\n\n".join(line for line in lines if line.strip())


def _require_google_genai() -> Any:
    try:
        from google import genai
    except ImportError as exc:
        raise RuntimeError(
            "google-genai is not installed; install it before using `we0 sing generate`"
        ) from exc
    return genai

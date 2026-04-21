from __future__ import annotations

import asyncio
import mimetypes
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field

from we0_agent.common.domain.entities.model_card import ModelCard
from we0_agent.core.provider.model_provider import model_card_manager


class VideoAnalysisResult(BaseModel):
    model_config = ConfigDict()

    text: str
    provider_id: str
    provider_family: str
    model_id: str
    source_path: str

    def render(self) -> str:
        return self.text


class VideoModelDescriptor(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider_id: str
    provider_family: str
    model_id: str
    api_key: str | None = Field(default=None, exclude=True)
    api_base: str | None = None

    @property
    def selector(self) -> str:
        return f"{self.provider_id}:{self.model_id}"


class VideoModelCatalog:
    @classmethod
    def list_models(cls) -> list[VideoModelDescriptor]:
        descriptors: list[VideoModelDescriptor] = []
        for model in _list_model_cards():
            if not cls._is_video_capable(model):
                continue
            if not model.provider_id or not model.provider_family:
                continue
            descriptors.append(VideoModelDescriptor(
                provider_id=model.provider_id,
                provider_family=model.provider_family,
                model_id=model.id,
                api_key=model.provider_api_key,
                api_base=model.provider_base_url,
            ))
        descriptors.sort(
            key=lambda item: (
                not bool(item.api_key),
                -cls._priority(item.model_id),
                item.provider_id,
                item.model_id,
            ),
        )
        return descriptors

    @classmethod
    def resolve(
            cls,
            *,
            selector: str | None = None,
            provider_id: str | None = None,
    ) -> VideoModelDescriptor:
        models = cls.list_models()
        if provider_id:
            normalized_provider = provider_id.strip()
            models = [item for item in models if item.provider_id == normalized_provider]
            if not models:
                raise ValueError(f"no enabled Gemini video models found under provider '{normalized_provider}'")

        normalized_selector = str(selector or "").strip()
        if not normalized_selector:
            if not models:
                raise ValueError("no enabled Gemini video models available")
            return models[0]

        selector_key = normalized_selector.lower()
        for descriptor in models:
            if selector_key in {descriptor.model_id.lower(), descriptor.selector.lower()}:
                return descriptor
        raise ValueError(f"video model not found or disabled: {normalized_selector}")

    @staticmethod
    def _is_video_capable(model: ModelCard) -> bool:
        if (model.provider_family or "").strip().lower() != "gemini":
            return False
        model_id = model.id.strip().lower()
        if "image-preview" in model_id:
            return False
        mode = model.get_mode()
        if mode in {"embedding", "image_generation", "audio_transcription", "audio_speech"}:
            return False
        return True

    @staticmethod
    def _priority(model_id: str) -> int:
        lowered = model_id.strip().lower()
        if "pro-preview" in lowered:
            return 500
        if "pro" in lowered:
            return 450
        if "flash-preview" in lowered:
            return 400
        if "flash" in lowered:
            return 350
        return 100


class VideoMimePolicy:
    _OVERRIDES: ClassVar[dict[str, str]] = {
        ".mkv": "video/x-matroska",
        ".m4v": "video/x-m4v",
        ".3gp": "video/3gpp",
    }

    @classmethod
    def resolve(cls, path: Path) -> str:
        suffix = path.suffix.strip().lower()
        if suffix in cls._OVERRIDES:
            return cls._OVERRIDES[suffix]
        guessed, _ = mimetypes.guess_type(path.name)
        if guessed:
            return guessed
        return "video/mp4"


class VideoAnalysisService:
    _POLL_INTERVAL_SECONDS: ClassVar[float] = 1.0
    _PROCESSING_TIMEOUT_SECONDS: ClassVar[float] = 300.0
    _MAX_OUTPUT_TOKENS: ClassVar[int] = 2048

    @classmethod
    def format_model_list(cls) -> str:
        models = VideoModelCatalog.list_models()
        if not models:
            return "No enabled Gemini video-analysis models available."
        return "\n".join(
            f"{'*' if idx == 0 else '-'} {item.selector}"
            for idx, item in enumerate(models)
        )

    @classmethod
    async def analyze(
            cls,
            source_path: str,
            prompt: str,
            *,
            model_selector: str | None = None,
            provider_id: str | None = None,
    ) -> VideoAnalysisResult:
        resolved_path = Path(source_path).expanduser().resolve()
        if not resolved_path.is_file():
            raise ValueError(f"video file not found: {resolved_path}")

        normalized_prompt = " ".join(str(prompt or "").split()).strip()
        if not normalized_prompt:
            raise ValueError("video analysis prompt cannot be empty")

        descriptor = VideoModelCatalog.resolve(
            selector=model_selector,
            provider_id=provider_id,
        )
        if not descriptor.api_key:
            raise ValueError(f"provider '{descriptor.provider_id}' has no API key configured")

        text = await asyncio.to_thread(
            cls._run_analysis_sync,
            descriptor,
            resolved_path,
            normalized_prompt,
        )
        return VideoAnalysisResult(
            text=text,
            provider_id=descriptor.provider_id,
            provider_family=descriptor.provider_family,
            model_id=descriptor.model_id,
            source_path=resolved_path.as_posix(),
        )

    @classmethod
    def _run_analysis_sync(
            cls,
            descriptor: VideoModelDescriptor,
            source_path: Path,
            prompt: str,
    ) -> str:
        genai = _require_google_genai()
        types = genai.types
        client = genai.Client(
            api_key=descriptor.api_key,
            http_options=types.HttpOptions(
                base_url=descriptor.api_base,
                timeout=int(cls._PROCESSING_TIMEOUT_SECONDS * 1000),
            ),
        )

        uploaded_file = client.files.upload(
            file=source_path.as_posix(),
            config=types.UploadFileConfig(
                mimeType=VideoMimePolicy.resolve(source_path),
                displayName=source_path.name,
            ),
        )
        uploaded_name = str(getattr(uploaded_file, "name", "") or "").strip()
        try:
            active_file = cls._wait_until_active(
                client=client,
                file_name=uploaded_name,
                uploaded_file=uploaded_file,
            )
            file_uri = str(getattr(active_file, "uri", "") or "").strip()
            mime_type = str(getattr(active_file, "mime_type", None) or getattr(active_file, "mimeType", None) or "").strip()
            if not file_uri or not mime_type:
                raise RuntimeError("uploaded Gemini file did not return a usable uri/mime type")

            response = client.models.generate_content(
                model=descriptor.model_id,
                contents=[
                    types.Part.from_text(text=prompt),
                    types.Part.from_uri(file_uri=file_uri, mime_type=mime_type),
                ],
                config=types.GenerateContentConfig(
                    maxOutputTokens=cls._MAX_OUTPUT_TOKENS,
                ),
            )
            text = str(getattr(response, "text", "") or "").strip()
            if not text:
                raise RuntimeError("video analysis returned empty content")
            return text
        finally:
            if uploaded_name:
                try:
                    client.files.delete(name=uploaded_name)
                except Exception:
                    pass

    @classmethod
    def _wait_until_active(
            cls,
            *,
            client: Any,
            file_name: str,
            uploaded_file: Any,
    ) -> Any:
        if not file_name:
            return uploaded_file

        genai = _require_google_genai()
        file_state_enum = getattr(genai.types, "FileState", None)

        import time
        started = time.monotonic()
        current = uploaded_file
        while True:
            state = getattr(current, "state", None)
            if state == getattr(file_state_enum, "ACTIVE", None) or str(state).upper().endswith("ACTIVE"):
                return current
            if state == getattr(file_state_enum, "FAILED", None) or str(state).upper().endswith("FAILED"):
                error = getattr(current, "error", None)
                raise RuntimeError(f"Gemini file processing failed: {error or state}")
            if time.monotonic() - started >= cls._PROCESSING_TIMEOUT_SECONDS:
                raise TimeoutError("timed out waiting for Gemini video file processing")
            time.sleep(cls._POLL_INTERVAL_SECONDS)
            current = client.files.get(name=file_name)


def _require_google_genai() -> Any:
    try:
        from google import genai
    except ImportError as exc:
        raise RuntimeError(
            "google-genai is not installed; install it before using `we0 video analyze`"
        ) from exc
    return genai


def _list_model_cards() -> list[ModelCard]:
    return model_card_manager.get_all_models(kind=None)

from __future__ import annotations

import asyncio
import shutil
import uuid
from pathlib import Path

from litellm import aspeech
from pydantic import BaseModel, ConfigDict

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.model_card import ModelCard
from we0_agent.core.provider.model_provider import model_card_manager


class SpeechArtifact(BaseModel):
    model_config = ConfigDict()

    path: str
    intermediate_path: str | None = None
    provider_id: str
    provider_family: str
    model_id: str
    voice: str


class We0SpeechService:
    _MAX_INPUT_CHARS = 4000

    @classmethod
    def output_dir(cls) -> Path:
        return Path(Constants.PathConstants.opt_put_path) / "speech"

    @classmethod
    async def synthesize(
        cls,
        text: str,
        *,
        model_selector: str | None,
        voice: str,
        project_root: str | None = None,
    ) -> SpeechArtifact:
        normalized_text = str(text or "").strip()
        if not normalized_text:
            raise ValueError("speech text cannot be empty")

        descriptor = cls._resolve_model(model_selector=model_selector, project_root=project_root)
        base_name = f"we0-tts-{uuid.uuid4().hex}"
        output_dir = cls.output_dir()
        output_dir.mkdir(parents=True, exist_ok=True)
        mp3_path = output_dir / f"{base_name}.mp3"
        ogg_path = output_dir / f"{base_name}.ogg"

        response = await aspeech(
            model=f"{descriptor.provider_family}/{descriptor.id}",
            voice=voice,
            input=normalized_text[: cls._MAX_INPUT_CHARS],
            api_base=descriptor.provider_base_url,
            api_key=descriptor.provider_api_key,
            organization=None,
            project=None,
            max_retries=1,
            timeout=600,
            client=None,
            optional_params={},
        )
        await asyncio.to_thread(response.stream_to_file, mp3_path)
        await cls._convert_to_ogg(source=mp3_path, target=ogg_path)
        return SpeechArtifact(
            path=ogg_path.as_posix(),
            intermediate_path=mp3_path.as_posix(),
            provider_id=descriptor.provider_id or "",
            provider_family=descriptor.provider_family or "",
            model_id=descriptor.id,
            voice=voice,
        )

    @classmethod
    async def cleanup(cls, artifact: SpeechArtifact) -> None:
        await asyncio.gather(
            asyncio.to_thread(cls._unlink_if_exists, Path(artifact.path)),
            asyncio.to_thread(
                cls._unlink_if_exists,
                Path(artifact.intermediate_path),
            ) if artifact.intermediate_path else asyncio.sleep(0),
        )

    @classmethod
    def _resolve_model(
        cls,
        *,
        model_selector: str | None,
        project_root: str | None,
    ) -> ModelCard:
        selector = str(model_selector or "").strip() or "tts-1-hd"
        return model_card_manager.resolve_model_selector(
            selector,
            kind="audio_speech",
            project_root=project_root,
        )

    @classmethod
    async def _convert_to_ogg(
        cls,
        *,
        source: Path,
        target: Path,
    ) -> None:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("ffmpeg is required for Telegram voice conversion")
        process = await asyncio.create_subprocess_exec(
            ffmpeg,
            "-y",
            "-i",
            source.as_posix(),
            "-c:a",
            "libopus",
            "-b:a",
            "64k",
            target.as_posix(),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        return_code = await process.wait()
        if return_code != 0 or not target.is_file():
            raise RuntimeError("ffmpeg failed to convert speech audio to ogg/opus")

    @staticmethod
    def _unlink_if_exists(path: Path | None) -> None:
        if path is None:
            return
        try:
            path.unlink(missing_ok=True)
        except OSError:
            return

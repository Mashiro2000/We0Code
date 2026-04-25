from __future__ import annotations

import asyncio
import base64
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import ClassVar, Sequence

import aiofiles
import httpx
from litellm import completion, image_edit, image_generation
from pydantic import BaseModel, ConfigDict, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.model_card import ModelCard
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.utils.lock import Lock


class ImageArtifact(BaseModel):
    model_config = ConfigDict()

    path: str
    manifest_path: str
    prompt: str
    provider_id: str
    provider_family: str
    model_id: str
    request_kind: str
    created_at: str
    reference_paths: tuple[str, ...] = ()
    revised_prompt: str | None = None


class ImageModelDescriptor(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider_id: str
    provider_family: str
    model_id: str
    api_key: str | None = Field(default=None, exclude=True)
    api_base: str | None = None
    aliases: tuple[str, ...] = ()

    @property
    def litellm_model(self) -> str:
        return f"{self.provider_family}/{self.model_id}"

    @property
    def selector(self) -> str:
        return f"{self.provider_id}:{self.model_id}"


class ImageModelPolicy:
    _ALIASES: ClassVar[dict[str, str]] = {
        "nano-banana": "gemini-3-pro-image-preview",
        "nano-banana-2": "gemini-3-pro-image-preview",
        "nano-banana-pro": "gemini-3-pro-image-preview",
    }
    _IMAGE_ID_PATTERNS: ClassVar[tuple[re.Pattern[str], ...]] = (
        re.compile(r"nano-banana", re.IGNORECASE),
        re.compile(r"gemini-.*image", re.IGNORECASE),
        re.compile(r"gpt-image", re.IGNORECASE),
        re.compile(r"dall-e", re.IGNORECASE),
        re.compile(r"imagen", re.IGNORECASE),
        re.compile(r"stable[-_ ]diffusion", re.IGNORECASE),
        re.compile(r"sdxl", re.IGNORECASE),
    )

    @classmethod
    def normalize_selector(cls, selector: str | None) -> str | None:
        raw = str(selector or "").strip()
        if not raw:
            return None
        return cls._ALIASES.get(raw.lower(), raw)

    @classmethod
    def aliases_for(cls, model_id: str) -> tuple[str, ...]:
        lowered = model_id.strip().lower()
        aliases = [
            alias
            for alias, target in cls._ALIASES.items()
            if target.strip().lower() == lowered
        ]
        return tuple(sorted(aliases))

    @classmethod
    def is_image_model(cls, model: ModelCard) -> bool:
        explicit_mode = model.mode
        if explicit_mode == "image_generation":
            return True
        resolved_mode = model.get_mode()
        if resolved_mode == "image_generation":
            return True
        model_id = model.id.strip()
        return any(pattern.search(model_id) for pattern in cls._IMAGE_ID_PATTERNS)

    @classmethod
    def priority(cls, descriptor: ImageModelDescriptor) -> int:
        model_id = descriptor.model_id.strip().lower()
        if "nano-banana" in model_id:
            return 500
        if model_id == "gemini-3-pro-image-preview":
            return 490
        if "gemini" in model_id and "image" in model_id:
            return 420
        if "gpt-image" in model_id:
            return 360
        if "imagen" in model_id:
            return 320
        if "dall-e" in model_id:
            return 280
        return 100


class ImageModelCatalog:
    @classmethod
    def list_models(cls) -> list[ImageModelDescriptor]:
        descriptors: list[ImageModelDescriptor] = []
        for model in model_card_manager.get_all_models(kind=None):
            if not ImageModelPolicy.is_image_model(model):
                continue
            if not model.provider_id or not model.provider_family:
                continue
            descriptors.append(ImageModelDescriptor(
                provider_id=model.provider_id,
                provider_family=model.provider_family,
                model_id=model.id,
                api_key=model.provider_api_key,
                api_base=model.provider_base_url,
                aliases=ImageModelPolicy.aliases_for(model.id),
            ))
        descriptors.sort(
            key=lambda item: (
                not bool(item.api_key),
                -ImageModelPolicy.priority(item),
                item.provider_id,
                item.model_id,
            )
        )
        return descriptors

    @classmethod
    def resolve(
        cls,
        *,
        selector: str | None = None,
        provider_id: str | None = None,
    ) -> ImageModelDescriptor:
        models = cls.list_models()
        if provider_id:
            provider_key = provider_id.strip()
            models = [item for item in models if item.provider_id == provider_key]
            if not models:
                raise ValueError(f"no enabled image models found under provider '{provider_key}'")

        normalized_selector = ImageModelPolicy.normalize_selector(selector)
        if normalized_selector is None:
            if not models:
                raise ValueError(
                    "no enabled image models available; enable a provider/model in the provider config first"
                )
            return models[0]

        selector_key = normalized_selector.strip().lower()
        for descriptor in models:
            if selector_key in {
                descriptor.model_id.lower(),
                descriptor.selector.lower(),
                descriptor.litellm_model.lower(),
                *[alias.lower() for alias in descriptor.aliases],
            }:
                return descriptor

        raise ValueError(f"image model not found or disabled: {normalized_selector}")


class ImagePayloadDecoder:
    _DATA_URL_RE: ClassVar[re.Pattern[str]] = re.compile(
        r"^data:(?P<mime>[^;]+);base64,(?P<payload>.+)$",
        re.IGNORECASE | re.DOTALL,
    )
    _MIME_TO_SUFFIX: ClassVar[dict[str, str]] = {
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
    }

    @classmethod
    def decode(cls, response: object) -> tuple[bytes, str]:
        try:
            return cls._decode_image_response(response)
        except ValueError:
            return cls._decode_completion_response(response)

    @classmethod
    def _download_remote_image(cls, url: str) -> tuple[bytes, str]:
        response = httpx.get(url, timeout=60.0, follow_redirects=True)
        response.raise_for_status()
        content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        suffix = cls._MIME_TO_SUFFIX.get(content_type, ".png")
        return response.content, suffix

    @classmethod
    def _decode_image_response(cls, response: object) -> tuple[bytes, str]:
        data_items = getattr(response, "data", None)
        if not data_items:
            raise ValueError("image backend returned no image payload")
        first_item = data_items[0]

        b64_json = getattr(first_item, "b64_json", None)
        if isinstance(b64_json, str) and b64_json.strip():
            return base64.b64decode(b64_json), ".png"

        url = getattr(first_item, "url", None)
        if isinstance(url, str) and url.strip():
            return cls._decode_url_payload(url.strip())

        raise ValueError("image backend returned an unsupported payload format")

    @classmethod
    def _decode_completion_response(cls, response: object) -> tuple[bytes, str]:
        choices = getattr(response, "choices", None)
        if not choices:
            raise ValueError("completion backend returned no choices")
        message = getattr(choices[0], "message", None)
        images = getattr(message, "images", None)
        if not images:
            raise ValueError("completion backend returned no generated image")

        first_image = images[0]
        direct_url = getattr(first_image, "url", None)
        if isinstance(direct_url, str) and direct_url.strip():
            return cls._decode_url_payload(direct_url.strip())

        image_url = getattr(first_image, "image_url", None)
        nested_url = getattr(image_url, "url", None)
        if isinstance(nested_url, str) and nested_url.strip():
            return cls._decode_url_payload(nested_url.strip())

        if isinstance(first_image, dict):
            image_url_mapping = first_image.get("image_url")
            if isinstance(image_url_mapping, dict):
                raw_url = image_url_mapping.get("url")
                if isinstance(raw_url, str) and raw_url.strip():
                    return cls._decode_url_payload(raw_url.strip())
            raw_url = first_image.get("url")
            if isinstance(raw_url, str) and raw_url.strip():
                return cls._decode_url_payload(raw_url.strip())

        raise ValueError("completion backend returned an unsupported image payload")

    @classmethod
    def _decode_url_payload(cls, url: str) -> tuple[bytes, str]:
        data_url_match = cls._DATA_URL_RE.match(url)
        if data_url_match is not None:
            mime = data_url_match.group("mime").strip().lower()
            payload = data_url_match.group("payload")
            suffix = cls._MIME_TO_SUFFIX.get(mime, ".png")
            return base64.b64decode(payload), suffix
        return cls._download_remote_image(url)


class ImageService:
    @classmethod
    def output_dir(cls) -> Path:
        return Path(Constants.PathConstants.opt_put_path) / "images"

    @classmethod
    def format_model_list(cls) -> str:
        models = ImageModelCatalog.list_models()
        if not models:
            return (
                "No enabled image models available.\n"
                "Enable one in the provider config first, for example Gemini image models."
            )

        default_selector = models[0].selector
        lines: list[str] = []
        for item in models:
            prefix = "*" if item.selector == default_selector else "-"
            alias_text = f" aliases={', '.join(item.aliases)}" if item.aliases else ""
            lines.append(
                f"{prefix} {item.selector} [{item.provider_family}]{alias_text}"
            )
        return "\n".join(lines)

    @classmethod
    async def generate(
        cls,
        prompt: str,
        *,
        model_selector: str | None = None,
        provider_id: str | None = None,
        output_path: str | None = None,
        reference_paths: tuple[str, ...] = (),
    ) -> ImageArtifact:
        descriptor = ImageModelCatalog.resolve(selector=model_selector, provider_id=provider_id)
        created_at = datetime.now(timezone.utc).isoformat()
        request_kind = "edit" if reference_paths else "generate"
        image_response = await asyncio.to_thread(
            cls._call_backend,
            descriptor,
            prompt.strip(),
            reference_paths,
        )
        image_bytes, suffix = await asyncio.to_thread(ImagePayloadDecoder.decode, image_response)
        target = cls._resolve_output_path(
            output_path=output_path,
            created_at=created_at,
            prefix="image",
            suffix=suffix,
        )
        revised_prompt = cls._extract_revised_prompt(image_response)
        artifact = ImageArtifact(
            path=target.as_posix(),
            manifest_path=cls._manifest_path(target).as_posix(),
            prompt=prompt.strip(),
            provider_id=descriptor.provider_id,
            provider_family=descriptor.provider_family,
            model_id=descriptor.model_id,
            request_kind=request_kind,
            created_at=created_at,
            reference_paths=reference_paths,
            revised_prompt=revised_prompt,
        )
        await cls._write_artifact(target, artifact, image_bytes)
        return artifact

    @classmethod
    def _call_backend(
        cls,
        descriptor: ImageModelDescriptor,
        prompt: str,
        reference_paths: tuple[str, ...],
    ) -> object:
        request_options = cls._request_options(descriptor)
        if reference_paths:
            image_inputs = cls._reference_inputs(
                descriptor=descriptor,
                reference_paths=reference_paths,
            )
            return image_edit(
                image=image_inputs,
                prompt=prompt,
                **request_options,
            )
        if descriptor.provider_family == "gemini":
            return completion(
                model=descriptor.litellm_model,
                messages=[{"role": "user", "content": prompt}],
                modalities=["image", "text"],
                api_key=descriptor.api_key,
                api_base=descriptor.api_base,
                custom_llm_provider=descriptor.provider_family,
            )
        return image_generation(
            prompt=prompt,
            **request_options,
        )

    @classmethod
    def _reference_inputs(
        cls,
        *,
        descriptor: ImageModelDescriptor,
        reference_paths: tuple[str, ...],
    ) -> Sequence[Path | bytes]:
        resolved_paths = [Path(path).expanduser().resolve() for path in reference_paths]
        if descriptor.provider_family == "gemini":
            return [path.read_bytes() for path in resolved_paths]
        return resolved_paths

    @classmethod
    def _request_options(cls, descriptor: ImageModelDescriptor) -> dict[str, str]:
        options: dict[str, str] = {
            "model": descriptor.litellm_model,
            "custom_llm_provider": descriptor.provider_family,
        }
        if descriptor.api_key:
            options["api_key"] = descriptor.api_key
        if descriptor.api_base:
            options["api_base"] = descriptor.api_base
        return options

    @classmethod
    def _resolve_output_path(
        cls,
        *,
        output_path: str | None,
        created_at: str,
        prefix: str,
        suffix: str,
    ) -> Path:
        if output_path:
            target = Path(output_path).expanduser()
            if not target.suffix:
                target = target.with_suffix(suffix)
            return target.resolve()

        stamp = datetime.fromisoformat(created_at).strftime("%Y%m%d-%H%M%S")
        token = uuid.uuid4().hex[:8]
        filename = f"{prefix}-{stamp}-{token}{suffix}"
        return (cls.output_dir() / filename).resolve()

    @classmethod
    def _manifest_path(cls, path: Path) -> Path:
        return path.with_suffix(path.suffix + ".json")

    @classmethod
    async def _write_artifact(
        cls,
        target: Path,
        artifact: ImageArtifact,
        image_bytes: bytes,
    ) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        manifest = cls._manifest_path(target)
        manifest_text = json.dumps(
            artifact.model_dump(mode="json"),
            ensure_ascii=False,
            indent=2,
        )
        async with await Lock.write(target.as_posix()):
            async with aiofiles.open(target, "wb") as handle:
                await handle.write(image_bytes)
        async with await Lock.write(manifest.as_posix()):
            async with aiofiles.open(manifest, "w", encoding="utf-8") as handle:
                await handle.write(manifest_text)

    @staticmethod
    def _extract_revised_prompt(response: object) -> str | None:
        data_items = getattr(response, "data", None)
        if not data_items:
            return None
        revised_prompt = getattr(data_items[0], "revised_prompt", None)
        if not isinstance(revised_prompt, str):
            return None
        normalized = revised_prompt.strip()
        return normalized or None

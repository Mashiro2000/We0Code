from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from acp.exceptions import RequestError
from acp.schema import (
    AudioContentBlock,
    BlobResourceContents,
    EmbeddedResourceContentBlock,
    ImageContentBlock,
    ResourceContentBlock,
    TextContentBlock,
    TextResourceContents,
)
from loguru import logger

from we0_agent.core.session.helper.loop_helper import resolve_prompt_parts
from we0_agent.core.session.message import FilePart, TextPart
from .helpers import text_from_prompt_block
from .models import PromptBlock


def _media_filename(*, uri: str | None, mime_type: str, prefix: str) -> str:
    if uri:
        parsed = urlparse(uri)
        candidate = Path(parsed.path).name
        if candidate:
            return candidate

    suffix = mimetypes.guess_extension(mime_type) or ""
    return f"{prefix}{suffix}"


def _data_url(mime_type: str, payload: str) -> str:
    return f"data:{mime_type};base64,{payload}"


def _resource_filename(*, uri: str, mime_type: str | None) -> str:
    parsed = urlparse(uri)
    candidate = Path(parsed.path).name
    if candidate:
        return candidate
    effective_mime = mime_type or "application/octet-stream"
    suffix = mimetypes.guess_extension(effective_mime) or ""
    return f"resource{suffix}"


def _resource_mime(*, uri: str, mime_type: str | None) -> str:
    if mime_type:
        return mime_type
    parsed = urlparse(uri)
    guessed, _encoding = mimetypes.guess_type(parsed.path)
    if guessed:
        return guessed
    return "text/plain"


def _part_summary(part: Any) -> dict[str, Any]:
    if isinstance(part, TextPart):
        return {
            "type": "text",
            "text_len": len(part.text),
            "synthetic": bool(part.synthetic),
        }
    if isinstance(part, FilePart):
        parsed = urlparse(part.url)
        return {
            "type": "file",
            "mime": part.mime,
            "filename": part.filename,
            "url_scheme": parsed.scheme or "",
        }
    return {"type": type(part).__name__}


async def prompt_blocks_to_parts(prompt: list[PromptBlock]) -> list[Any]:
    parts: list[Any] = []
    for block in prompt:
        if isinstance(block, TextContentBlock):
            parts.extend(await resolve_prompt_parts(block.text))
            continue
        if isinstance(block, ResourceContentBlock):
            parsed = urlparse(block.uri)
            if parsed.scheme == "file":
                filename = block.name or block.title or Path(parsed.path).name or block.uri
                mime = _resource_mime(uri=block.uri, mime_type=block.mime_type)
                parts.append(FilePart(
                    id="",
                    message_id="",
                    session_id="",
                    mime=mime,
                    filename=filename,
                    url=block.uri,
                ))
            else:
                parts.append(TextPart(id="", message_id="", session_id="", text=text_from_prompt_block(block)))
            continue
        if isinstance(block, EmbeddedResourceContentBlock):
            resource = block.resource
            if isinstance(resource, TextResourceContents):
                text = f"[Embedded resource: {resource.uri}]\n{resource.text}"
                parts.append(TextPart(id="", message_id="", session_id="", text=text))
                continue
            if isinstance(resource, BlobResourceContents):
                mime = resource.mime_type or "application/octet-stream"
                filename = _resource_filename(uri=resource.uri, mime_type=mime)
                if not mime.startswith("image/"):
                    parts.append(TextPart(
                        id="",
                        message_id="",
                        session_id="",
                        text=f"[Embedded resource provided: {filename} ({mime})]",
                    ))
                parts.append(FilePart(
                    id="",
                    message_id="",
                    session_id="",
                    mime=mime,
                    filename=filename,
                    url=_data_url(mime, resource.blob),
                ))
                continue
            raise RequestError.invalid_params(
                {"message": f"Unsupported resource variant: {type(resource).__name__}"})
            continue
        if isinstance(block, ImageContentBlock):
            parts.append(FilePart(
                id="",
                message_id="",
                session_id="",
                mime=block.mime_type,
                filename=_media_filename(uri=block.uri, mime_type=block.mime_type, prefix="image"),
                url=_data_url(block.mime_type, block.data),
            ))
            continue
        if isinstance(block, AudioContentBlock):
            filename = _media_filename(uri=None, mime_type=block.mime_type, prefix="audio")
            parts.append(TextPart(
                id="",
                message_id="",
                session_id="",
                text=f"[Audio input provided: {filename} ({block.mime_type})]",
            ))
            parts.append(FilePart(
                id="",
                message_id="",
                session_id="",
                mime=block.mime_type,
                filename=filename,
                url=_data_url(block.mime_type, block.data),
            ))
            continue
        raise RequestError.invalid_params({"message": f"Unsupported prompt block type: {type(block).__name__}"})
    logger.debug("[ACP] prompt mapped to parts={}", [_part_summary(part) for part in parts])
    return parts

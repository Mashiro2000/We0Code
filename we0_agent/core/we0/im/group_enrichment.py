from __future__ import annotations

import html
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, cast

import httpx
from litellm import atranscription
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from we0_agent.common.domain.entities.model_card import ModelCard
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.provider.shared_config import ProviderRuntimeStore
from we0_agent.core.session.llm import CompletionInput, completion, resolve_llm_params
from we0_agent.core.we0.im.attachment_semantics import TelegramAttachmentSemantics
from we0_agent.core.we0.im.models import IMAttachment, IMInboundMessage
from we0_agent.core.we0.prompts.runtime_im import We0IMRuntimePrompts
from we0_agent.core.we0.runtime.tool_model import We0ToolModelResolver
from we0_agent.core.we0.storage.emotion_storage import EmotionData, EmotionStorage
from we0_agent.core.we0.video.service import VideoAnalysisService


class TelegramVoiceTranscriptionTarget(BaseModel):
    model_config = ConfigDict()

    model: str
    api_key: str | None = None
    api_base: str | None = None


class TelegramVoiceTranscriptionRequest(BaseModel):
    model_config = ConfigDict()

    scope: Literal["group", "private"] = "group"
    project_dir: str
    chat_id: str
    sender_name: str
    message_id: str | None = None
    attachment_path: str
    attachment_kind: str = "audio"


class TelegramGroupLinkSummaryRequest(BaseModel):
    model_config = ConfigDict()

    project_dir: str
    chat_id: str
    text: str


class TelegramGroupLinkSummary(BaseModel):
    model_config = ConfigDict()

    url: str
    rendered_text: str


class TelegramGroupImageSummaryRequest(BaseModel):
    model_config = ConfigDict()

    project_dir: str
    chat_id: str
    sender_name: str
    message_id: str | None = None
    text: str = ""
    attachments: list[IMAttachment] = Field(default_factory=list)

    @property
    def attachment_count(self) -> int:
        return len(self.attachments)


class TelegramGroupImageSummary(BaseModel):
    model_config = ConfigDict()

    rendered_text: str


class TelegramGroupVideoSummaryRequest(BaseModel):
    model_config = ConfigDict()

    project_dir: str
    chat_id: str
    sender_name: str
    message_id: str | None = None
    text: str = ""
    attachment_path: str


class TelegramGroupVideoSummary(BaseModel):
    model_config = ConfigDict()

    rendered_text: str


class TelegramGroupHistoryMessage(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    sender_name: str = Field(alias="from")
    text: str = ""
    is_bot: bool = Field(default=False, alias="isBot")

    def render(self) -> str:
        speaker = "We0" if self.is_bot else self.sender_name
        return f"[{speaker}]: {self.text[:150]}"


class TelegramGroupContextEmotionAnalysis(BaseModel):
    model_config = ConfigDict()

    mood: str
    valence: int
    reason: str


class TelegramGroupEnrichmentService:
    _URL_RE = re.compile(r"https?://[^\s<>)\"']+", re.IGNORECASE)
    _MEDIA_URL_RE = re.compile(r"\.(?:jpg|jpeg|png|gif|webp|mp4|mov|avi|pdf)$", re.IGNORECASE)
    _TITLE_RE = re.compile(r"<title[^>]*>([^<]+)</title>", re.IGNORECASE)
    _BODY_RE = re.compile(r"<body[^>]*>([\s\S]*?)</body>", re.IGNORECASE)
    _STRIP_RE = re.compile(r"<[^>]+>")
    _SCRIPT_RE = re.compile(r"<script[^>]*>[\s\S]*?</script>", re.IGNORECASE)
    _STYLE_RE = re.compile(r"<style[^>]*>[\s\S]*?</style>", re.IGNORECASE)
    _NAV_RE = re.compile(r"<nav[^>]*>[\s\S]*?</nav>", re.IGNORECASE)
    _FOOTER_RE = re.compile(r"<footer[^>]*>[\s\S]*?</footer>", re.IGNORECASE)
    _HEADER_RE = re.compile(r"<header[^>]*>[\s\S]*?</header>", re.IGNORECASE)
    _LINK_GENERIC_PREFIX_RE = re.compile(
        r"^(?:(?:this|the)\s+(?:webpage|page|article|post|link|site)\s+"
        r"(?:is\s+about|covers|describes|talks\s+about|explains|summarizes)\s*)",
        re.IGNORECASE,
    )
    _IMAGE_PREFIX_RE = re.compile(
        r"^(?:(?:the|this|these)\s+(?:image|images|photo|photos|photo set|album)\s+shows?\s+)",
        re.IGNORECASE,
    )
    _GENERIC_MEDIA_CAPTION_RE = re.compile(
        r"^(?:"
        r"look at this|check this|watch this|see this|this|that|"
        r"看这个|看看这个|看下这个|你看这个|你看下这个|这个|这个呢|瞅这个"
        r")$",
        re.IGNORECASE,
    )
    _RECENT_URL_TTL_SECONDS = 600.0
    _MAX_FETCHED_URLS = 2
    _MAX_CONTENT_CHARS = 3000
    _MAX_RENDERED_CHARS = 500
    _MAX_IMAGE_RENDERED_CHARS = 220
    _MAX_VIDEO_RENDERED_CHARS = 240
    _MAX_EMOTION_HISTORY_MESSAGES = 10

    def __init__(self) -> None:
        self._recently_fetched_urls: dict[str, float] = {}

    def build_group_voice_request(
            self,
            *,
            project_dir: str,
            message: IMInboundMessage,
    ) -> TelegramVoiceTranscriptionRequest | None:
        if message.conversation.platform != "telegram" or not message.conversation.chat_id.startswith("-"):
            return None
        return self._build_voice_request(
            project_dir=project_dir,
            message=message,
            scope="group",
        )

    def build_private_voice_request(
            self,
            *,
            project_dir: str,
            message: IMInboundMessage,
    ) -> TelegramVoiceTranscriptionRequest | None:
        if message.conversation.platform != "telegram" or message.conversation.chat_id.startswith("-"):
            return None
        return self._build_voice_request(
            project_dir=project_dir,
            message=message,
            scope="private",
        )

    def build_link_request(
            self,
            *,
            project_dir: str,
            message: IMInboundMessage,
    ) -> TelegramGroupLinkSummaryRequest | None:
        if message.conversation.platform != "telegram" or not message.conversation.chat_id.startswith("-"):
            return None
        text = str(message.text or "").strip()
        if not text:
            return None
        if not self._URL_RE.search(text):
            return None
        return TelegramGroupLinkSummaryRequest(
            project_dir=project_dir,
            chat_id=message.conversation.chat_id,
            text=text,
        )

    def build_image_request(
            self,
            *,
            project_dir: str,
            message: IMInboundMessage,
    ) -> TelegramGroupImageSummaryRequest | None:
        if message.conversation.platform != "telegram" or not message.conversation.chat_id.startswith("-"):
            return None
        if not any(attachment.kind == "image" for attachment in message.attachments):
            return None
        return TelegramGroupImageSummaryRequest(
            project_dir=project_dir,
            chat_id=message.conversation.chat_id,
            sender_name=message.sender_name or message.sender_id or "Someone",
            message_id=message.message_id,
            text=str(message.text or "").strip(),
            attachments=[attachment.model_copy(deep=True) for attachment in message.attachments],
        )

    def build_video_request(
            self,
            *,
            project_dir: str,
            message: IMInboundMessage,
    ) -> TelegramGroupVideoSummaryRequest | None:
        if message.conversation.platform != "telegram" or not message.conversation.chat_id.startswith("-"):
            return None
        first_video = next(
            (attachment for attachment in message.attachments if attachment.kind == "video"),
            None,
        )
        if first_video is None:
            return None
        return TelegramGroupVideoSummaryRequest(
            project_dir=project_dir,
            chat_id=message.conversation.chat_id,
            sender_name=message.sender_name or message.sender_id or "Someone",
            message_id=message.message_id,
            text=str(message.text or "").strip(),
            attachment_path=first_video.path,
        )

    async def transcribe_voice(
            self,
            request: TelegramVoiceTranscriptionRequest,
    ) -> str | None:
        attachment_path = Path(request.attachment_path).expanduser().resolve()
        if not attachment_path.is_file():
            return None

        target = self._resolve_transcription_target(project_dir=request.project_dir)
        if target is None:
            return None

        try:
            with attachment_path.open("rb") as audio_file:
                response = await atranscription(
                    model=target.model,
                    file=audio_file,
                    api_key=target.api_key,
                    api_base=target.api_base,
                    timeout=60,
                )
        except Exception as exc:
            logger.debug(
                "[TelegramGroupEnrichment] voice transcription failed chat_id={} path={} error={}",
                request.chat_id,
                attachment_path,
                exc,
            )
            return None

        transcript = self._extract_transcript_text(response)
        if not transcript:
            return None
        return transcript[:300].strip()

    async def summarize_links(
            self,
            request: TelegramGroupLinkSummaryRequest,
    ) -> list[TelegramGroupLinkSummary]:
        results: list[TelegramGroupLinkSummary] = []
        for url in self._extract_urls(request.text):
            if not self._reserve_url(url):
                continue
            rendered = await self._summarize_one_url(
                project_dir=request.project_dir,
                url=url,
            )
            if not rendered:
                continue
            results.append(TelegramGroupLinkSummary(url=url, rendered_text=rendered))
        return results

    async def summarize_images(
            self,
            request: TelegramGroupImageSummaryRequest,
    ) -> list[TelegramGroupImageSummary]:
        image_blocks = TelegramAttachmentSemantics.image_content_blocks(request.attachments)
        if not image_blocks:
            return []

        try:
            provider_id, model_id = We0ToolModelResolver.resolve_profile()
        except Exception:
            return []

        prompt = self._image_summary_prompt(request)
        try:
            raw = await completion(CompletionInput(
                provider_id=provider_id,
                model_id=model_id,
                system=[We0IMRuntimePrompts.image_summary_system_prompt(request)],
                messages=[{
                    "role": "user",
                    "content": [
                        *image_blocks,
                        {"type": "text", "text": prompt},
                    ],
                }],
                temperature=0.0,
                max_tokens=96,
            ))
        except Exception as exc:
            logger.debug(
                "[TelegramGroupEnrichment] image summary failed chat_id={} message_id={} error={}",
                request.chat_id,
                request.message_id,
                exc,
            )
            return []

        rendered = self._normalize_image_summary(str(raw or ""), sender_name=request.sender_name)
        if not rendered:
            return []
        return [TelegramGroupImageSummary(rendered_text=rendered)]

    async def summarize_videos(
            self,
            request: TelegramGroupVideoSummaryRequest,
    ) -> list[TelegramGroupVideoSummary]:
        prompt = self._video_summary_prompt(request)
        try:
            result = await VideoAnalysisService.analyze(
                request.attachment_path,
                prompt,
            )
        except Exception as exc:
            logger.debug(
                "[TelegramGroupEnrichment] video summary failed chat_id={} message_id={} error={}",
                request.chat_id,
                request.message_id,
                exc,
            )
            return []

        rendered = self._normalize_video_summary(result.text, sender_name=request.sender_name)
        if not rendered:
            return []
        return [TelegramGroupVideoSummary(rendered_text=rendered)]

    async def analyze_context_emotion(
            self,
            *,
            project_dir: str,
            chat_id: str,
            recent_messages: list[dict[str, object]],
    ) -> TelegramGroupContextEmotionAnalysis | None:
        parsed = self._parse_recent_history(recent_messages)
        if not parsed:
            return None

        try:
            provider_id, model_id = We0ToolModelResolver.resolve_profile()
        except Exception:
            return None

        transcript = "\n".join(item.render() for item in parsed[-self._MAX_EMOTION_HISTORY_MESSAGES:])
        if not transcript.strip():
            return None

        try:
            raw = await completion(CompletionInput(
                provider_id=provider_id,
                model_id=model_id,
                system=[self._context_emotion_system_prompt()],
                messages=[{"role": "user", "content": transcript}],
                temperature=0.0,
                max_tokens=64,
            ))
        except Exception as exc:
            logger.debug(
                "[TelegramGroupEnrichment] context emotion failed chat_id={} error={}",
                chat_id,
                exc,
            )
            return None

        analysis = self._parse_context_emotion(str(raw or ""))
        if analysis is None:
            return None

        await EmotionStorage.write_context(chat_id, EmotionData(
            mood=analysis.mood,
            energy=5,
            valence=analysis.valence,
            description=analysis.reason,
            updated=datetime.now(timezone.utc).isoformat(),
        ))
        return analysis

    @classmethod
    def _raw_message(cls, message: IMInboundMessage) -> dict[str, object] | None:
        raw_update = message.metadata.get("raw_update")
        if not isinstance(raw_update, dict):
            return None
        raw_message = raw_update.get("message")
        if not isinstance(raw_message, dict):
            return None
        return raw_message

    @classmethod
    def _image_summary_system_prompt(cls, request: TelegramGroupImageSummaryRequest) -> str:
        subject = "one Telegram group image" if request.attachment_count <= 1 else "one Telegram group photo set"
        plurality_rule = (
            ""
            if request.attachment_count <= 1
            else " If multiple photos belong to one album/message, summarize the shared point of the set instead of listing frames one by one.\n"
        )
        return (
            f"You summarize {subject} into a short room-context line for We0. "
            "Focus on what matters socially.\n"
            "- If it is a screenshot or image containing text, say what the text is ABOUT, not a full OCR dump.\n"
            "- If it is a meme, say the joke, roast, or vibe.\n"
            "- If it is food, name the food or dining vibe.\n"
            "- If it is a real-world photo, name the scene/object/person and why it matters in chat.\n"
            "- If the user's caption/text adds the joke, tension, or why the room would react, fold that into the line.\n"
            "- Ignore generic captions like 'look at this' when they add no social meaning.\n"
            "- Prefer the socially relevant gist over visual minutiae.\n"
            f"{plurality_rule}"
            "Do not say 'the image shows' or 'this is an image of'. "
            "Do not dump every word. Keep it to one concise line."
        )

    @classmethod
    def _image_summary_prompt(cls, request: TelegramGroupImageSummaryRequest) -> str:
        meaningful_caption = cls._meaningful_media_caption(request.text)
        caption_note = f'Relevant caption/text clue: "{meaningful_caption}"\n' if meaningful_caption else ""
        attachment_note = (
            ""
            if request.attachment_count <= 1
            else (
                f"Attachment count: {request.attachment_count}\n"
                "These photos belong to the same Telegram album/message. Capture the shared social point, not a frame-by-frame list.\n"
            )
        )
        return We0IMRuntimePrompts.image_summary_user_prompt(
            request=request,
            attachment_note=attachment_note,
            caption_note=caption_note,
        )

    @classmethod
    def _normalize_image_summary(cls, raw: str, *, sender_name: str) -> str | None:
        normalized = " ".join(str(raw or "").split()).strip().strip('"')
        if not normalized:
            return None
        normalized = cls._IMAGE_PREFIX_RE.sub("", normalized)
        if len(normalized) > cls._MAX_IMAGE_RENDERED_CHARS:
            normalized = normalized[: cls._MAX_IMAGE_RENDERED_CHARS].rstrip() + "..."
        return f"🖼 {sender_name}: {normalized}"

    @classmethod
    def _video_summary_prompt(cls, request: TelegramGroupVideoSummaryRequest) -> str:
        meaningful_caption = cls._meaningful_media_caption(request.text)
        caption_note = f'Relevant caption/text clue: "{meaningful_caption}"\n' if meaningful_caption else ""
        return We0IMRuntimePrompts.video_summary_user_prompt(
            request=request,
            caption_note=caption_note,
        )

    @classmethod
    def _normalize_video_summary(cls, raw: str, *, sender_name: str) -> str | None:
        normalized = " ".join(str(raw or "").split()).strip().strip('"')
        if not normalized:
            return None
        normalized = re.sub(r"^(?:the video shows|this video shows|the clip shows|this clip shows)\s+", "", normalized, flags=re.IGNORECASE)
        if len(normalized) > cls._MAX_VIDEO_RENDERED_CHARS:
            normalized = normalized[: cls._MAX_VIDEO_RENDERED_CHARS].rstrip() + "..."
        return f"🎬 {sender_name}: {normalized}"

    def _build_voice_request(
            self,
            *,
            project_dir: str,
            message: IMInboundMessage,
            scope: Literal["group", "private"],
    ) -> TelegramVoiceTranscriptionRequest | None:
        raw_message = self._raw_message(message)
        if raw_message is None:
            return None
        if not isinstance(raw_message.get("voice"), dict) and not isinstance(raw_message.get("audio"), dict):
            return None

        attachment = self._first_audio_attachment(message)
        if attachment is None:
            return None

        sender_name = str(message.sender_name or message.sender_id or "Unknown").strip() or "Unknown"
        attachment_kind = "voice" if isinstance(raw_message.get("voice"), dict) else "audio"
        return TelegramVoiceTranscriptionRequest(
            scope=scope,
            project_dir=project_dir,
            chat_id=message.conversation.chat_id,
            sender_name=sender_name,
            message_id=str(message.message_id or "").strip() or None,
            attachment_path=attachment.as_posix(),
            attachment_kind=attachment_kind,
        )

    @staticmethod
    def _first_audio_attachment(message: IMInboundMessage) -> Path | None:
        for attachment in message.attachments:
            if attachment.kind != "audio":
                continue
            path = Path(attachment.path).expanduser().resolve()
            if path.is_file():
                return path
        return None

    def _resolve_transcription_target(
            self,
            *,
            project_dir: str,
    ) -> TelegramVoiceTranscriptionTarget | None:
        configured_models = model_card_manager.get_all_models(
            kind="audio_transcription",
            project_root=project_dir,
        )
        if configured_models:
            return self._configured_transcription_target(configured_models[0])

        providers = ProviderRuntimeStore.load(project_dir) or {}
        for provider in providers.values():
            if not provider.enabled or provider.family != "openai":
                continue
            if not provider.api_key:
                continue
            return TelegramVoiceTranscriptionTarget(
                model="openai/whisper-1",
                api_key=provider.api_key,
                api_base=provider.base_url,
            )
        return None

    @staticmethod
    def _configured_transcription_target(model: ModelCard) -> TelegramVoiceTranscriptionTarget:
        params = resolve_llm_params(model)
        return TelegramVoiceTranscriptionTarget(
            model=params.model,
            api_key=params.api_key,
            api_base=params.base_url,
        )

    @staticmethod
    def _extract_transcript_text(response: object) -> str:
        if isinstance(response, dict):
            payload = cast(dict[str, object], response)
            text = payload.get("text")
            return str(text).strip() if isinstance(text, str) else ""

        text = getattr(response, "text", None)
        if isinstance(text, str):
            return text.strip()

        model_dump = getattr(response, "model_dump", None)
        if callable(model_dump):
            dumped = model_dump()
            if isinstance(dumped, dict):
                dumped_text = dumped.get("text")
                if isinstance(dumped_text, str):
                    return dumped_text.strip()
        return ""

    @classmethod
    def _meaningful_media_caption(cls, raw: str | None) -> str | None:
        normalized = " ".join((raw or "").split()).strip()
        if not normalized:
            return None
        if cls._GENERIC_MEDIA_CAPTION_RE.fullmatch(normalized):
            return None
        return normalized

    def _extract_urls(self, text: str) -> list[str]:
        urls: list[str] = []
        seen: set[str] = set()
        for match in self._URL_RE.findall(text):
            url = match.strip().rstrip(".,!?;:")
            if not url or url in seen:
                continue
            seen.add(url)
            if self._MEDIA_URL_RE.search(url):
                continue
            if "t.me/" in url:
                continue
            urls.append(url)
            if len(urls) >= self._MAX_FETCHED_URLS:
                break
        return urls

    def _reserve_url(self, url: str) -> bool:
        now = time.time()
        self._recently_fetched_urls = {
            key: value
            for key, value in self._recently_fetched_urls.items()
            if (now - value) < self._RECENT_URL_TTL_SECONDS
        }
        if url in self._recently_fetched_urls:
            return False
        self._recently_fetched_urls[url] = now
        return True

    async def _summarize_one_url(
            self,
            *,
            project_dir: str,
            url: str,
    ) -> str | None:
        title, body = await self._fetch_page_text(url)
        if not title and len(body) < 50:
            return None

        summary = await self._llm_summarize(
            project_dir=project_dir,
            url=url,
            title=title,
            body=body,
        )
        return self._render_link_summary(
            url=url,
            title=title,
            summary=summary,
            body=body,
        )

    async def _fetch_page_text(self, url: str) -> tuple[str, str]:
        try:
            async with httpx.AsyncClient(
                follow_redirects=True,
                headers={"User-Agent": "Mozilla/5.0 (compatible; We0Bot/1.0)"},
                timeout=10.0,
            ) as client:
                response = await client.get(url)
            response.raise_for_status()
        except Exception as exc:
            logger.debug("[TelegramGroupEnrichment] url fetch failed url={} error={}", url, exc)
            return "", ""

        content_type = response.headers.get("content-type", "")
        if "text/html" not in content_type and "text/plain" not in content_type:
            return "", ""

        raw = response.text
        title_match = self._TITLE_RE.search(raw)
        title = html.unescape(title_match.group(1).strip()) if title_match else ""

        body_match = self._BODY_RE.search(raw)
        body_source = body_match.group(1) if body_match else raw
        body = self._clean_html(body_source)
        return title[:200], body[:self._MAX_CONTENT_CHARS]

    @classmethod
    def _clean_html(cls, raw: str) -> str:
        stripped = cls._SCRIPT_RE.sub(" ", raw)
        stripped = cls._STYLE_RE.sub(" ", stripped)
        stripped = cls._NAV_RE.sub(" ", stripped)
        stripped = cls._FOOTER_RE.sub(" ", stripped)
        stripped = cls._HEADER_RE.sub(" ", stripped)
        stripped = cls._STRIP_RE.sub(" ", stripped)
        stripped = html.unescape(stripped)
        return re.sub(r"\s+", " ", stripped).strip()

    @staticmethod
    async def _llm_summarize(
            *,
            project_dir: str,
            url: str,
            title: str,
            body: str,
    ) -> str | None:
        try:
            provider_id, model_id = We0ToolModelResolver.resolve_profile()
        except Exception:
            return None

        prompt = We0IMRuntimePrompts.webpage_summary_user_prompt(
            title=title,
            url=url,
            body=body,
        )
        try:
            raw = await completion(CompletionInput(
                provider_id=provider_id,
                model_id=model_id,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.0,
                max_tokens=150,
            ))
        except Exception as exc:
            logger.debug("[TelegramGroupEnrichment] url summary failed url={} error={}", url, exc)
            return None
        summary = str(raw or "").strip()
        return summary or None

    @classmethod
    def _render_link_summary(
            cls,
            *,
            url: str,
            title: str,
            summary: str | None,
            body: str,
    ) -> str | None:
        normalized_summary = cls._normalize_link_summary(title=title, summary=summary)
        if normalized_summary:
            rendered = f"[Link: {url}] {title + ' — ' if title else ''}{normalized_summary}"
            return rendered[:cls._MAX_RENDERED_CHARS].strip()

        title_text = " ".join(title.split()).strip()
        if title_text:
            rendered = f"[Link: {url}] {title_text}"
            return rendered[:cls._MAX_RENDERED_CHARS].strip()

        fallback_body = " ".join(body.split()).strip()
        if not fallback_body:
            return None
        rendered = f"[Link: {url}] {fallback_body[:200]}"
        return rendered[:400].strip()

    @classmethod
    def _normalize_link_summary(
            cls,
            *,
            title: str,
            summary: str | None,
    ) -> str | None:
        normalized = " ".join((summary or "").split()).strip().strip('"').strip("'").strip()
        if not normalized:
            return None
        normalized = cls._LINK_GENERIC_PREFIX_RE.sub("", normalized).strip()
        normalized = cls._strip_repeated_title(title=title, summary=normalized)
        if not normalized:
            return None
        return normalized

    @staticmethod
    def _strip_repeated_title(
            *,
            title: str,
            summary: str,
    ) -> str:
        title_text = " ".join(title.split()).strip().strip('"').strip("'").strip()
        if not title_text:
            return summary
        summary_compare = summary.rstrip("。.!！?？").strip()
        title_compare = title_text.rstrip("。.!！?？").strip()
        if summary_compare.casefold() == title_compare.casefold():
            return ""
        for separator in (" — ", " - ", ": ", "："):
            prefix = f"{title_text}{separator}"
            if summary.casefold().startswith(prefix.casefold()):
                return summary[len(prefix):].strip()
        return summary

    @staticmethod
    def _context_emotion_system_prompt() -> str:
        return We0IMRuntimePrompts.context_emotion_system_prompt()

    @staticmethod
    def _parse_context_emotion(raw: str) -> TelegramGroupContextEmotionAnalysis | None:
        first_line = raw.strip().splitlines()[0] if raw.strip() else ""
        if not first_line:
            return None
        parts = [part.strip() for part in first_line.split("|")]
        if len(parts) < 3:
            return None
        mood = parts[0] or "neutral"
        try:
            valence = max(0, min(10, int(parts[1])))
        except ValueError:
            valence = 5
        reason = "|".join(parts[2:]).strip() or "recent group context"
        return TelegramGroupContextEmotionAnalysis(
            mood=mood,
            valence=valence,
            reason=reason[:60],
        )

    @staticmethod
    def _parse_recent_history(
            recent_messages: list[dict[str, object]],
    ) -> list[TelegramGroupHistoryMessage]:
        parsed: list[TelegramGroupHistoryMessage] = []
        for raw in recent_messages:
            try:
                parsed.append(TelegramGroupHistoryMessage.model_validate(raw))
            except Exception:
                continue
        return parsed

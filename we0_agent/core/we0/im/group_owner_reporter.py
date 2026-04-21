from __future__ import annotations

import json
import re
from typing import Literal

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from we0_agent.core.provider.model_provider import model_card_manager  # compatibility alias for tests
from we0_agent.core.session.llm import CompletionInput, completion
from we0_agent.core.we0.im.attachment_semantics import TelegramAttachmentSemantics
from we0_agent.core.we0.im.models import IMAttachment, IMInboundMessage
from we0_agent.core.we0.prompts.runtime_im import We0IMRuntimePrompts
from we0_agent.core.we0.runtime.tool_model import We0ToolModelResolver
from we0_agent.core.we0.storage.group_log_storage import GroupLogStorage
from we0_agent.core.we0.storage.user_profile_storage import UserProfileStorage


class TelegramGroupOwnerReportHistoryMessage(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    sender_name: str = Field(alias="from")
    text: str = ""
    is_bot: bool = Field(default=False, alias="isBot")

    def render(self) -> str:
        speaker = "We0" if self.is_bot else self.sender_name
        return f"[{speaker}]: {self.text}"


class TelegramGroupOwnerReportRequest(BaseModel):
    project_dir: str
    chat_id: str
    chat_title: str | None = None
    sender_id: str
    sender_name: str | None = None
    sender_username: str | None = None
    text: str = ""
    attachment_count: int = 0
    attachments: list[IMAttachment] = Field(default_factory=list)
    owner_reference: str
    owner_name: str | None = None
    owner_telegram_id: str | None = None
    owner_username: str | None = None
    recent_messages: list[TelegramGroupOwnerReportHistoryMessage] = Field(default_factory=list)

    @property
    def sender_label(self) -> str:
        return self.sender_name or self.sender_id or "Someone"

    @property
    def group_label(self) -> str:
        if self.chat_title and self.chat_title != "Unknown Group":
            return self.chat_title
        return f"group {self.chat_id}"


class TelegramGroupOwnerReportDecision(BaseModel):
    action: Literal["skip", "report"] = "skip"
    reason: Literal[
        "skip",
        "explicit_owner_request",
        "critical_issue",
        "milestone",
        "gossip",
        "model_unavailable",
        "classifier_skip",
        "classifier_error",
    ] = "skip"
    summary: str | None = None
    ack_emoji: str | None = None
    suppress_prompt: bool = False


class _TelegramGroupOwnerReportModelDecision(BaseModel):
    action: Literal["skip", "report"] = "skip"
    reason: Literal["critical_issue", "milestone", "gossip"] | None = None
    summary: str | None = None
    ack_emoji: str | None = None
    suppress_prompt: bool = False


class TelegramGroupOwnerReportService:
    _JSON_OBJECT_RE = re.compile(r"\{[\s\S]*\}")
    _TRIVIAL_ACK_RE = re.compile(
        r"^(?:ok|okay|k|kk|嗯+|哦+|噢+|好+|收到|1|6|66+|666+|nb|nice|哈哈+|hhh+|lol+|😂+|🤣+|👌+|👍+)$",
        re.IGNORECASE,
    )
    _SYMBOL_ONLY_RE = re.compile(r"^[\W_]+$", re.UNICODE)
    _EN_REPORT_VERBS = (
        "tell",
        "report",
        "pass",
        "forward",
        "relay",
        "let",
        "notify",
        "ping",
        "update",
    )
    _ZH_REPORT_VERBS = (
        "告诉",
        "转告",
        "报告",
        "汇报",
        "通知",
        "跟",
        "让",
        "告知",
        "捎话",
    )
    _CANDIDATE_TOKENS = (
        "bug",
        "broken",
        "broke",
        "crash",
        "error",
        "incident",
        "security",
        "leak",
        "password",
        "token",
        "key",
        "prod",
        "outage",
        "fixed",
        "fix",
        "shipped",
        "launch",
        "launched",
        "done",
        "finished",
        "milestone",
        "weird",
        "awkward",
        "chaotic",
        "gossip",
        "funny",
        "hilarious",
        "wtf",
        "lol",
        "lmao",
        "离谱",
        "尴尬",
        "社死",
        "抽象",
        "炸裂",
        "奇怪",
        "诡异",
        "哈哈",
        "报错",
        "异常",
        "崩",
        "挂了",
        "泄露",
        "漏洞",
        "密码",
        "修好",
        "修复",
        "上线",
        "发布",
        "完成",
        "搞定",
    )
    _OBVIOUS_CRITICAL_RE = re.compile(
        r"线上炸了|线上挂了|prod(?:uction)?\s+(?:down|outage|broken)|"
        r"security\s+(?:issue|incident|leak)|data\s+leak|credential\s+leak|"
        r"token\s+leak|password\s+leak|严重(?:报错|故障|事故)|"
        r"(?:服务|系统|线上).{0,8}(?:崩了|挂了|炸了|故障)|"
        r"(?:泄露|漏洞).{0,8}(?:了|啦)?",
        re.IGNORECASE,
    )
    _OBVIOUS_MILESTONE_RE = re.compile(
        r"发版了|上线了|发布了|修好了|修复了|搞定了|完成了|"
        r"shipped|launched|released|fixed|resolved|done|completed|"
        r"rolled\s+out|deployed",
        re.IGNORECASE,
    )
    _OBVIOUS_GOSSIP_RE = re.compile(
        r"太?离谱了?|社死|尴尬死了?|抽象|逆天|炸裂|好狗血|"
        r"笑死(?:我了)?|绷不住了|大型.{0,8}现场|翻车了|awkward|chaotic|wtf|cringe|hilarious",
        re.IGNORECASE,
    )
    _OWNER_SHOULD_KNOW_RE = re.compile(
        r"owner\s+(?:should|needs?\s+to)\s+know|"
        r"老板(?:得|应该)?知道|"
        r"主人(?:得|应该)?知道|"
        r"老大(?:得|应该)?知道|"
        r"让.{0,8}(?:知道|看见|听到)|"
        r"得让.{0,8}(?:知道|看见|听到)",
        re.IGNORECASE,
    )
    _SHORT_CONTEXTUAL_FOLLOW_UP_RE = re.compile(
        r"^(?:"
        r"然后呢|然后?|接着呢|后面呢|后来呢|"
        r"and then|what now|what happened next|no way|真的假的|草|卧槽|我靠|wtf"
        r")$",
        re.IGNORECASE,
    )
    _SHORT_GOSSIP_CONTINUATION_RE = re.compile(
        r"^(?:"
        r"真的假的|真假的|no way|wtf|草|卧槽|我靠|"
        r"笑死(?:我了)?|绷不住了|哈哈(?:哈+)?|hhh+|lol|lmao|"
        r"awkward|cringe|离谱|太离谱了"
        r")$",
        re.IGNORECASE,
    )

    async def decide(
            self,
            *,
            project_dir: str,
            message: IMInboundMessage,
            recent_messages: list[dict[str, object]],
    ) -> TelegramGroupOwnerReportDecision:
        skip_reason = self._skip_reason(message)
        if skip_reason is not None:
            return TelegramGroupOwnerReportDecision(reason="skip")

        request = await self._build_request(
            project_dir=project_dir,
            message=message,
            recent_messages=recent_messages,
        )
        if self._is_owner_sender(request):
            return TelegramGroupOwnerReportDecision(reason="skip")

        explicit = self._explicit_owner_request_decision(request)
        if explicit is not None:
            return explicit

        obvious = self._obvious_signal_decision(request)
        if obvious is not None:
            return obvious

        if not self._should_consider_classifier(request):
            return TelegramGroupOwnerReportDecision(reason="skip")

        return await self._classify(request)

    async def _build_request(
            self,
            *,
            project_dir: str,
            message: IMInboundMessage,
            recent_messages: list[dict[str, object]],
    ) -> TelegramGroupOwnerReportRequest:
        profile = await UserProfileStorage.read()
        group_info = await GroupLogStorage.describe(message.conversation.chat_id)

        parsed_recent_messages: list[TelegramGroupOwnerReportHistoryMessage] = []
        for raw in recent_messages[-6:]:
            try:
                parsed_recent_messages.append(TelegramGroupOwnerReportHistoryMessage.model_validate(raw))
            except Exception:
                continue

        return TelegramGroupOwnerReportRequest(
            project_dir=project_dir,
            chat_id=message.conversation.chat_id,
            chat_title=group_info.title if group_info is not None else None,
            sender_id=message.sender_id,
            sender_name=message.sender_name,
            sender_username=str(message.metadata.get("telegram_sender_username") or "").strip().lstrip("@") or None,
            text=self._normalize_text(message.text),
            attachment_count=len(message.attachments),
            attachments=list(message.attachments),
            owner_reference=profile.owner_reference_text(),
            owner_name=profile.name.strip() or None,
            owner_telegram_id=profile.frontmatter.get("telegram_id", "").strip() or None,
            owner_username=profile.frontmatter.get("telegram_username", "").strip() or None,
            recent_messages=parsed_recent_messages,
        )

    @classmethod
    def _skip_reason(cls, message: IMInboundMessage) -> str | None:
        update_type = str(message.metadata.get("telegram_update_type") or "").strip().lower()
        if update_type in {"callback_query", "message_reaction"}:
            return update_type
        if bool(message.metadata.get("telegram_sender_is_bot")):
            return "bot_sender"
        if str(message.metadata.get("telegram_command_name") or "").strip():
            return "command"

        has_reportable_images = cls._has_reportable_image_attachments(message.attachments)
        normalized_text = cls._normalize_text(message.text)
        if not normalized_text:
            if message.attachments and not has_reportable_images:
                return "attachment_only"
            if not has_reportable_images:
                return "empty"
        if cls._TRIVIAL_ACK_RE.fullmatch(normalized_text) and not has_reportable_images:
            return "trivial"
        if cls._SYMBOL_ONLY_RE.fullmatch(normalized_text) and not has_reportable_images:
            return "symbol_only"
        return None

    @classmethod
    def _explicit_owner_request_decision(
            cls,
            request: TelegramGroupOwnerReportRequest,
    ) -> TelegramGroupOwnerReportDecision | None:
        text = request.text
        if not text:
            return None
        if not cls._references_owner(text, request):
            return None
        if not cls._contains_report_intent(text) and not cls._owner_should_know_intent(text):
            return None

        summary = (
            f"{request.sender_label} in {request.group_label} asked me to tell you: "
            f"{cls._clip_text(text, limit=220)}"
        )
        return TelegramGroupOwnerReportDecision(
            action="report",
            reason="explicit_owner_request",
            summary=summary,
            ack_emoji="👌",
            suppress_prompt=True,
        )

    @classmethod
    def _should_consider_classifier(cls, request: TelegramGroupOwnerReportRequest) -> bool:
        if cls._has_reportable_image_attachments(request.attachments):
            return True
        combined = cls._combined_signal_text(request)
        if len(combined) < 12:
            return False
        lowered = combined.casefold()
        return any(token in lowered for token in cls._CANDIDATE_TOKENS)

    @classmethod
    def _obvious_signal_decision(
            cls,
            request: TelegramGroupOwnerReportRequest,
    ) -> TelegramGroupOwnerReportDecision | None:
        text = request.text
        reason = cls._obvious_reason(text)
        if reason == "gossip" and cls._looks_like_short_contextual_follow_up(text):
            reason = None
        if reason is None:
            reason = cls._contextual_obvious_reason(request, text=text)
        if reason is None:
            return None
        return TelegramGroupOwnerReportDecision(
            action="report",
            reason=reason,
            summary=cls._fallback_summary(request, reason=reason),
            ack_emoji=cls._default_ack_emoji(reason),
            suppress_prompt=False,
        )

    @classmethod
    def _contextual_obvious_reason(
            cls,
            request: TelegramGroupOwnerReportRequest,
            *,
            text: str,
    ) -> Literal["critical_issue", "milestone", "gossip"] | None:
        context_reason = cls._obvious_reason(cls._combined_signal_text(request))
        if context_reason is None:
            return None

        if cls._looks_like_short_contextual_follow_up(text):
            if context_reason in {"critical_issue", "milestone"}:
                return context_reason
            if context_reason == "gossip" and cls._looks_like_short_gossip_continuation(text):
                return context_reason
            return None

        if cls._has_reportable_image_attachments(request.attachments):
            return context_reason

        normalized = cls._normalize_text(text)
        if not normalized:
            return None
        if len(normalized) <= 8 and cls._TRIVIAL_ACK_RE.fullmatch(normalized):
            return context_reason
        return None

    @classmethod
    def _obvious_reason(
            cls,
            text: str | None,
    ) -> Literal["critical_issue", "milestone", "gossip"] | None:
        normalized = cls._normalize_text(text)
        if not normalized:
            return None
        if cls._OBVIOUS_CRITICAL_RE.search(normalized):
            return "critical_issue"
        if cls._OBVIOUS_MILESTONE_RE.search(normalized):
            return "milestone"
        if cls._OBVIOUS_GOSSIP_RE.search(normalized):
            return "gossip"
        return None

    async def _classify(
            self,
            request: TelegramGroupOwnerReportRequest,
    ) -> TelegramGroupOwnerReportDecision:
        try:
            provider_id, model_id = We0ToolModelResolver.resolve_profile()
        except Exception:
            try:
                provider_id, model_id = model_card_manager.get_tier_model_ids(
                    "fast",
                    project_root=request.project_dir,
                )
            except Exception:
                return TelegramGroupOwnerReportDecision(reason="model_unavailable")

        try:
            raw = await completion(CompletionInput(
                provider_id=provider_id,
                model_id=model_id,
                system=[We0IMRuntimePrompts.group_owner_report_system_prompt()],
                messages=[{"role": "user", "content": self._build_user_content(request)}],
                temperature=0.0,
                max_tokens=160,
            ))
        except Exception as exc:
            logger.debug("[GroupOwnerReport] classification failed: {}", exc)
            return TelegramGroupOwnerReportDecision(reason="classifier_error")

        parsed = self._parse_decision(raw)
        if parsed is None:
            return TelegramGroupOwnerReportDecision(reason="classifier_error")
        if parsed.action != "report":
            return TelegramGroupOwnerReportDecision(reason="classifier_skip")

        reason = parsed.reason or "gossip"
        summary = self._normalize_summary(parsed.summary)
        if not summary:
            summary = self._fallback_summary(request, reason=reason)

        ack_emoji = parsed.ack_emoji or self._default_ack_emoji(reason)
        return TelegramGroupOwnerReportDecision(
            action="report",
            reason=reason,
            summary=summary,
            ack_emoji=ack_emoji,
            suppress_prompt=bool(parsed.suppress_prompt),
        )

    @staticmethod
    def _system_prompt() -> str:
        return We0IMRuntimePrompts.group_owner_report_system_prompt()

    @classmethod
    def _user_prompt(cls, request: TelegramGroupOwnerReportRequest) -> str:
        recent = "\n".join(item.render() for item in request.recent_messages) or "(no recent history)"
        attachment_hint = cls._attachment_hint(request.attachments)
        rendered_message = request.text or attachment_hint or "[attachment]"
        return We0IMRuntimePrompts.group_owner_report_user_prompt(
            request=request,
            recent=recent,
            attachment_hint=attachment_hint,
            rendered_message=rendered_message,
        )

    @classmethod
    def _build_user_content(cls, request: TelegramGroupOwnerReportRequest) -> str | list[dict[str, object]]:
        image_blocks = TelegramAttachmentSemantics.image_content_blocks(request.attachments)
        if not image_blocks:
            return cls._user_prompt(request)
        return [
            *image_blocks,
            {
                "type": "text",
                "text": cls._user_prompt(request),
            },
        ]

    @classmethod
    def _parse_decision(cls, raw: str) -> _TelegramGroupOwnerReportModelDecision | None:
        text = raw.strip()
        if not text or text.upper().startswith("SKIP"):
            return _TelegramGroupOwnerReportModelDecision()
        match = cls._JSON_OBJECT_RE.search(text)
        if match is None:
            return None
        try:
            payload = json.loads(match.group())
        except (json.JSONDecodeError, ValueError):
            return None
        try:
            return _TelegramGroupOwnerReportModelDecision.model_validate(payload)
        except Exception:
            return None

    @classmethod
    def _references_owner(cls, text: str, request: TelegramGroupOwnerReportRequest) -> bool:
        lowered = text.casefold()
        owner_tokens = {
            "owner",
            "the owner",
            "主人",
            "老板",
            "老大",
            "你主人",
            "你老板",
        }
        if request.owner_name:
            owner_tokens.add(request.owner_name.casefold())
        if request.owner_username:
            owner_tokens.add(request.owner_username.casefold())
            owner_tokens.add(f"@{request.owner_username.casefold()}")
        return any(token and token in lowered for token in owner_tokens)

    @classmethod
    def _is_owner_sender(cls, request: TelegramGroupOwnerReportRequest) -> bool:
        if request.sender_id and request.owner_telegram_id and request.sender_id == request.owner_telegram_id:
            return True
        if request.sender_username and request.owner_username:
            return request.sender_username.casefold() == request.owner_username.lstrip("@").casefold()
        return False

    @classmethod
    def _contains_report_intent(cls, text: str) -> bool:
        lowered = text.casefold()
        if any(token in lowered for token in cls._EN_REPORT_VERBS):
            return True
        return any(token in text for token in cls._ZH_REPORT_VERBS)

    @classmethod
    def _owner_should_know_intent(cls, text: str) -> bool:
        return bool(cls._OWNER_SHOULD_KNOW_RE.search(text))

    @staticmethod
    def _normalize_text(text: str | None) -> str:
        return " ".join((text or "").split()).strip()

    @classmethod
    def _looks_like_short_contextual_follow_up(cls, text: str | None) -> bool:
        normalized = cls._normalize_text(text)
        if not normalized:
            return False
        if len(normalized) > 16:
            return False
        return bool(cls._SHORT_CONTEXTUAL_FOLLOW_UP_RE.fullmatch(normalized))

    @classmethod
    def _looks_like_short_gossip_continuation(cls, text: str | None) -> bool:
        normalized = cls._normalize_text(text)
        if not normalized:
            return False
        if len(normalized) > 20:
            return False
        return bool(cls._SHORT_GOSSIP_CONTINUATION_RE.fullmatch(normalized))

    @staticmethod
    def _normalize_summary(summary: str | None) -> str | None:
        normalized = " ".join((summary or "").split()).strip().strip('"').strip("'").strip()
        if not normalized:
            return None
        return TelegramGroupOwnerReportService._clip_text(normalized, limit=260)

    @staticmethod
    def _clip_text(text: str, *, limit: int) -> str:
        normalized = " ".join(text.split()).strip()
        if len(normalized) <= limit:
            return normalized
        return normalized[: limit - 1].rstrip() + "…"

    @classmethod
    def _fallback_summary(
            cls,
            request: TelegramGroupOwnerReportRequest,
            *,
            reason: Literal["critical_issue", "milestone", "gossip"],
    ) -> str:
        source_text = cls._clip_text(cls._summary_source_text(request), limit=220)
        attachment_phrase = cls._attachment_private_phrase(request.attachments)
        attachment_hint = cls._attachment_hint(request.attachments)
        if attachment_phrase and attachment_hint and source_text == attachment_hint:
            if reason == "critical_issue":
                return (
                    f"Heads up from {request.group_label}: {request.sender_label} just shared "
                    f"{attachment_phrase} that may show something serious."
                )
            if reason == "milestone":
                return (
                    f"Quick update from {request.group_label}: {request.sender_label} just shared "
                    f"{attachment_phrase} that looks milestone-worthy."
                )
            return (
                f"Tiny gossip from {request.group_label}: {request.sender_label} just dropped "
                f"{attachment_phrase} that felt worth privately sharing."
            )
        if reason == "critical_issue":
            return f"Heads up from {request.group_label}: {request.sender_label} said {source_text}"
        if reason == "milestone":
            return f"Quick update from {request.group_label}: {request.sender_label} said {source_text}"
        return f"Tiny gossip from {request.group_label}: {request.sender_label} said {source_text}"

    @staticmethod
    def _default_ack_emoji(reason: Literal["critical_issue", "milestone", "gossip"]) -> str | None:
        if reason == "critical_issue":
            return "👀"
        if reason == "milestone":
            return "🎉"
        if reason == "gossip":
            return "😂"
        return None

    @classmethod
    def _combined_signal_text(cls, request: TelegramGroupOwnerReportRequest) -> str:
        fragments = cls._recent_human_message_texts(request, limit=4)
        if request.text:
            fragments.append(request.text)
        return " \n ".join(fragments).strip()

    @classmethod
    def _summary_source_text(cls, request: TelegramGroupOwnerReportRequest) -> str:
        current = cls._normalize_text(request.text)
        if cls._has_reportable_image_attachments(request.attachments) and cls._prefers_attachment_focus(current):
            attachment_hint = cls._attachment_hint(request.attachments)
            if cls._looks_like_short_contextual_follow_up(current):
                fragments = cls._recent_human_message_texts(request, limit=2)
                if fragments and attachment_hint:
                    fragments.append(attachment_hint)
                    return " / ".join(fragments)
            return attachment_hint or "[attachment]"
        if len(current) >= 16 or not request.recent_messages:
            return current or cls._attachment_hint(request.attachments) or "[attachment]"
        fragments = cls._recent_human_message_texts(request, limit=2)
        if current:
            fragments.append(current)
        elif attachment_hint := cls._attachment_hint(request.attachments):
            fragments.append(attachment_hint)
        if not fragments:
            return "[attachment]"
        return " / ".join(fragments)

    @classmethod
    def _recent_human_message_texts(
            cls,
            request: TelegramGroupOwnerReportRequest,
            *,
            limit: int,
    ) -> list[str]:
        entries: list[tuple[int, str, bool]] = []
        for index, message in enumerate(request.recent_messages):
            if message.is_bot:
                continue
            normalized = cls._normalize_text(message.text)
            if normalized:
                entries.append((
                    index,
                    normalized,
                    cls._history_message_matches_sender(message, request),
                ))
        if limit <= 0 or len(entries) <= limit:
            return [text for _, text, _ in entries]

        same_sender_entries = [entry for entry in entries if entry[2]]
        if not same_sender_entries:
            return [text for _, text, _ in entries[-limit:]]

        selected = same_sender_entries[-limit:]
        remaining = limit - len(selected)
        if remaining > 0:
            anchor_index = same_sender_entries[-1][0]
            prior_context = [
                entry
                for entry in entries
                if entry[0] < anchor_index and not entry[2]
            ]
            selected = [*prior_context[-remaining:], *selected]
        selected.sort(key=lambda entry: entry[0])
        return [text for _, text, _ in selected]

    @classmethod
    def _history_message_matches_sender(
            cls,
            message: TelegramGroupOwnerReportHistoryMessage,
            request: TelegramGroupOwnerReportRequest,
    ) -> bool:
        current_sender = cls._normalize_sender_key(request.sender_name or request.sender_label)
        history_sender = cls._normalize_sender_key(message.sender_name)
        if not current_sender or not history_sender:
            return False
        return current_sender == history_sender

    @staticmethod
    def _normalize_sender_key(sender_name: str | None) -> str:
        return " ".join((sender_name or "").split()).strip().casefold()

    @classmethod
    def _has_reportable_image_attachments(cls, attachments: list[IMAttachment]) -> bool:
        return bool(TelegramAttachmentSemantics.image_content_blocks(attachments))

    @staticmethod
    def _attachment_hint(attachments: list[IMAttachment]) -> str | None:
        if not attachments:
            return None
        return TelegramAttachmentSemantics.attachment_hint(attachments)

    @classmethod
    def _prefers_attachment_focus(cls, text: str | None) -> bool:
        normalized = cls._normalize_text(text)
        if not normalized:
            return True
        if cls._TRIVIAL_ACK_RE.fullmatch(normalized):
            return True
        if cls._SYMBOL_ONLY_RE.fullmatch(normalized):
            return True
        return len(normalized) <= 4

    @classmethod
    def _attachment_private_phrase(cls, attachments: list[IMAttachment]) -> str | None:
        if not attachments:
            return None
        image_count = sum(1 for attachment in attachments if attachment.kind == "image")
        if image_count >= 2:
            return "a photo set"
        first = attachments[0]
        if bool(first.metadata.get("telegram_image_document")):
            return "an image file"
        if first.kind == "image":
            return "a photo"
        if first.kind == "video":
            return "a video"
        if first.kind in {"audio", "voice"}:
            return "a voice note"
        filename = str(first.filename or "").strip()
        if filename:
            return f'a file ("{filename}")'
        return "a file"

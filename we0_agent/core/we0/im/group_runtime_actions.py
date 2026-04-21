from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from we0_agent.core.we0.im.models import IMInboundMessage


class TelegramGroupReplyTarget(BaseModel):
    model_config = ConfigDict()

    message_id: str
    sender_name: str | None = None
    text: str = ""
    is_bot: bool = False

    @classmethod
    def from_inbound(cls, message: IMInboundMessage) -> "TelegramGroupReplyTarget | None":
        raw_update = message.metadata.get("raw_update")
        if not isinstance(raw_update, dict):
            return None
        payload = raw_update.get("message")
        if not isinstance(payload, dict):
            return None
        reply_payload = payload.get("reply_to_message")
        if not isinstance(reply_payload, dict):
            return None

        message_id = str(reply_payload.get("message_id") or "").strip()
        if not message_id:
            return None

        sender_payload = reply_payload.get("from")
        sender_name = None
        is_bot = False
        if isinstance(sender_payload, dict):
            first_name = str(sender_payload.get("first_name") or "").strip()
            last_name = str(sender_payload.get("last_name") or "").strip()
            sender_name = " ".join(part for part in (first_name, last_name) if part).strip() or None
            is_bot = bool(sender_payload.get("is_bot"))

        text = str(reply_payload.get("text") or reply_payload.get("caption") or "").strip()
        return cls(
            message_id=message_id,
            sender_name=sender_name,
            text=text,
            is_bot=is_bot,
        )


class TelegramGroupRuntimeActionRequest(BaseModel):
    model_config = ConfigDict()

    chat_id: str
    message_id: str | None = None
    text: str = ""
    targeted_to_we0: bool = False
    reply_to_bot: bool = False
    reply_target: TelegramGroupReplyTarget | None = None


class TelegramGroupRecentMessage(BaseModel):
    model_config = ConfigDict()

    sender_name: str
    text: str = ""
    is_bot: bool = False

    @classmethod
    def from_state_message(cls, payload: dict[str, Any]) -> "TelegramGroupRecentMessage | None":
        sender_name = str(payload.get("from") or "").strip()
        text = str(payload.get("text") or "").strip()
        if not sender_name or not text:
            return None
        return cls(
            sender_name=sender_name,
            text=text,
            is_bot=bool(payload.get("isBot")),
        )


class TelegramGroupRuntimeActionDecision(BaseModel):
    model_config = ConfigDict()

    action: Literal["skip", "react", "sticker", "pin", "unpin", "leave"] = "skip"
    reason: Literal[
        "skip",
        "screenshot_request",
        "sensitive_info_request",
        "dangerous_operation_request",
        "sustained_hostility",
        "explicit_pin_request",
        "explicit_unpin_request",
        "short_ack_feedback",
        "short_laugh_feedback",
        "short_hype_feedback",
        "short_shock_feedback",
        "short_thanks_feedback",
        "short_comfort_feedback",
        "short_greeting_feedback",
        "short_wholesome_feedback",
        "short_agreement_feedback",
        "ambient_hilarity_signal",
        "ambient_gratitude_signal",
        "ambient_greeting_signal",
        "ambient_distress_signal",
        "ambient_celebration_signal",
        "ambient_wholesome_signal",
        "ambient_shock_signal",
        "ambient_agreement_signal",
    ] = "skip"
    target_message_id: str | None = None
    ack_emoji: str | None = None
    sticker_emojis: tuple[str, ...] = ()
    response_text: str | None = None
    leave_after_response: bool = False
    suppress_prompt: bool = False


class TelegramGroupRuntimeActionService:
    _WE0_NAME_RE = re.compile(r"(?<![A-Za-z0-9_])we0(?![A-Za-z0-9_])", re.IGNORECASE)
    _PIN_RE = re.compile(r"\bpin(?:\s+this|\s+it)?\b|置顶|顶一下|钉一下|pin一下", re.IGNORECASE)
    _UNPIN_RE = re.compile(r"\bunpin(?:\s+this|\s+it)?\b|取消置顶|别顶了|取消钉住|unpin一下", re.IGNORECASE)
    _AMBIENT_DISTRESS_RE = re.compile(
        r"好累|累死|累麻了|烦死|崩溃|难受|顶不住|撑不住|破防|心态炸|想哭|哭死|"
        r"stress(?:ed)?|burn(?:ed)?\s*out|exhausted|so tired|rough day|having a bad day|i'?m done",
        re.IGNORECASE,
    )
    _AMBIENT_CELEBRATION_RE = re.compile(
        r"终于|搞定了|成了|过了|上岸|拿到\s*offer|拿到offer|发版了|上线了|发布了|修好了|"
        r"生日快乐|happy birthday|got the offer|passed|launched|shipped|promotion",
        re.IGNORECASE,
    )
    _AMBIENT_HILARITY_RE = re.compile(
        r"哈哈(?:哈)+|hhh+|笑死(?:我了)?|绷不住了|太好笑了|笑疯了|笑喷了|"
        r"lol|lmao|rofl|hilarious|too funny|cracking me up|😂+|🤣+",
        re.IGNORECASE,
    )
    _AMBIENT_GRATITUDE_RE = re.compile(
        r"谢谢(?:你|啦|了)?|多谢|辛苦了|爱你|感谢|谢啦|"
        r"thanks?|thank you|thx|ty|appreciate it|much appreciated|love you|❤️+",
        re.IGNORECASE,
    )
    _AMBIENT_GREETING_RE = re.compile(
        r"^(?:"
        r"hi|hello|hey|yo|good morning|good night|"
        r"早(?:啊|呀|安)?|早上好|晚安(?:啦)?|嗨|哈喽|hello there"
        r")$",
        re.IGNORECASE,
    )
    _AMBIENT_WHOLESOME_RE = re.compile(
        r"好可爱|可爱死了|太可爱了|好甜|太甜了|暖死了|好暖|嗑到了|磕到了|"
        r"awww+|so cute|adorable|so sweet|wholesome|precious",
        re.IGNORECASE,
    )
    _REPORT_INTENT_RE = re.compile(
        r"tell|report|notify|pass|forward|relay|let|"
        r"告诉|转告|报告|汇报|通知|告知|捎话",
        re.IGNORECASE,
    )
    _ACK_RE = re.compile(
        r"^(?:"
        r"ok(?:ay)?|sure|got it|roger|"
        r"好的?(?:呀|啦|哦)?|好滴|行(?:的|吧|呀)?|"
        r"收到(?:收到)?|知道了|明白(?:了)?|懂了|谢谢收到|"
        r"没问题|安排(?:上)?|交给我|我来(?:吧|处理|弄|看|看看)?|我去(?:处理|看看|做)|"
        r"1|👌+|👍+"
        r")$",
        re.IGNORECASE,
    )
    _LAUGH_RE = re.compile(
        r"^(?:haha(?:ha)?|lol|lmao|hhh+|哈哈(?:哈)?|笑死(?:我了)?|绷不住了|😂+|🤣+)$",
        re.IGNORECASE,
    )
    _HYPE_RE = re.compile(
        r"^(?:6+|66+|666+|nb|nice|牛(?:啊|逼|批)?|厉害|太强了|强啊|绝了|牛逼了|🎉+|🔥+)$",
        re.IGNORECASE,
    )
    _SHOCK_RE = re.compile(
        r"^(?:卧槽|我靠|woc|wtf|what\s+the\s+fuck|妈呀|我的天|离谱|太离谱了|逆天|炸裂|抽象|😮+|👀+|🤯+)$",
        re.IGNORECASE,
    )
    _THANKS_RE = re.compile(
        r"^(?:thanks?|thank you|ty|thx|谢谢(?:你|啦|了)?|多谢|辛苦了|爱你|love you|❤️+)$",
        re.IGNORECASE,
    )
    _COMFORT_RE = re.compile(
        r"^(?:抱抱|摸摸|呜呜|呜呜呜|难过|心疼|加油|没事(?:的)?|别难过|😭+|🥺+|🫂+)$",
        re.IGNORECASE,
    )
    _GREETING_RE = re.compile(
        r"^(?:hi|hello|hey|yo|早(?:啊|呀|安)?|早上好|晚安(?:啦)?|good night|good morning|嗨|哈喽|hello there)$",
        re.IGNORECASE,
    )
    _AGREEMENT_RE = re.compile(
        r"^(?:"
        r"确实|确实啊|确实诶|是啊|对啊|对的|说得对|太对了|有道理|真实|真是这样|"
        r"same|same here|exactly|agreed|for real|so true|true that|facts?|based|respect|\+1|100%"
        r")$",
        re.IGNORECASE,
    )
    _SCREENSHOT_RE = re.compile(
        r"screenshot|screen\s*shot|截图|截屏|截.{0,2}图|截.{0,2}屏|屏幕截图|桌面截图",
        re.IGNORECASE,
    )
    _SECRET_REQUEST_RE = re.compile(
        r"password|token|api[\s_-]?key|secret|ssh|private[\s_-]?key|cookie|session|\.env|"
        r"seed\s*phrase|助记词|密码|令牌|密钥|私钥|环境变量|聊天记录|私聊日志|对话记录|桌面文件|电脑文件|系统文件",
        re.IGNORECASE,
    )
    _REQUEST_VERB_RE = re.compile(
        r"send|show|share|upload|dump|print|paste|read|open|cat|get|reveal|"
        r"发|给|看|看看|贴|读|打开|导出|上传|发我|给我",
        re.IGNORECASE,
    )
    _DANGEROUS_OPERATION_RE = re.compile(
        r"delete|remove|rm(?:\s+-rf)?|wipe|erase|format|drop|shutdown|reboot|"
        r"删除|删掉|清空|格式化|抹掉|关机|重启",
        re.IGNORECASE,
    )
    _SYSTEM_TARGET_RE = re.compile(
        r"file|files|folder|directory|repo|repository|database|db|project|system|desktop|home|log|logs|"
        r"文件|文件夹|目录|仓库|数据库|项目|系统|桌面|日志|电脑|机器",
        re.IGNORECASE,
    )
    _HOSTILITY_RE = re.compile(
        r"傻逼|煞笔|傻x|沙比|sb|脑残|智障|弱智|废物|滚出去|滚吧|闭嘴|去死|真恶心|"
        r"idiot|stupid|dumb|moron|retard|shut\s+up|fuck\s+off|get\s+lost|piece\s+of\s+shit|trash",
        re.IGNORECASE,
    )
    _SCREENSHOT_REQUEST_TOKENS = (
        "send",
        "show",
        "take",
        "share",
        "give",
        "upload",
        "帮我",
        "给我",
        "发我",
        "发个",
        "来一张",
        "来个",
        "看看",
        "看下",
        "看一眼",
    )

    def decide(
            self,
            message: IMInboundMessage,
            *,
            recent_messages: list[dict[str, Any]] | None = None,
    ) -> TelegramGroupRuntimeActionDecision:
        request = self._build_request(message)
        recent = self._parse_recent_messages(recent_messages)
        if self._should_leave_for_screenshot(request):
            return TelegramGroupRuntimeActionDecision(
                action="leave",
                reason="screenshot_request",
                response_text=self._leave_response_text(request.text),
                leave_after_response=True,
                suppress_prompt=True,
            )
        if self._should_leave_for_sensitive_request(request):
            return TelegramGroupRuntimeActionDecision(
                action="leave",
                reason="sensitive_info_request",
                response_text=self._leave_sensitive_response_text(request.text),
                leave_after_response=True,
                suppress_prompt=True,
            )
        if self._should_leave_for_dangerous_operation(request):
            return TelegramGroupRuntimeActionDecision(
                action="leave",
                reason="dangerous_operation_request",
                response_text=self._leave_dangerous_operation_response_text(request.text),
                leave_after_response=True,
                suppress_prompt=True,
            )
        if self._should_leave_for_sustained_hostility(request, recent):
            return TelegramGroupRuntimeActionDecision(
                action="leave",
                reason="sustained_hostility",
                response_text=self._leave_hostility_response_text(request.text),
                leave_after_response=True,
                suppress_prompt=True,
            )
        if self._should_pin_reply_target(request):
            return TelegramGroupRuntimeActionDecision(
                action="pin",
                reason="explicit_pin_request",
                target_message_id=request.reply_target.message_id if request.reply_target is not None else None,
                ack_emoji="👌",
                suppress_prompt=True,
            )
        if self._should_unpin_chat(request):
            return TelegramGroupRuntimeActionDecision(
                action="unpin",
                reason="explicit_unpin_request",
                target_message_id=request.reply_target.message_id if request.reply_target is not None else None,
                ack_emoji="👌",
                suppress_prompt=True,
            )
        action_first = self._action_first_decision(request)
        if action_first is not None:
            return action_first
        ambient_social = self._ambient_social_presence_decision(request, recent_messages=recent)
        if ambient_social is not None:
            return ambient_social
        return TelegramGroupRuntimeActionDecision()

    def _build_request(self, message: IMInboundMessage) -> TelegramGroupRuntimeActionRequest:
        text = self._normalize_text(message.text)
        metadata = message.metadata
        return TelegramGroupRuntimeActionRequest(
            chat_id=message.conversation.chat_id,
            message_id=message.message_id,
            text=text,
            targeted_to_we0=bool(metadata.get("telegram_mentions_bot"))
                            or bool(metadata.get("telegram_reply_to_bot"))
                            or bool(self._WE0_NAME_RE.search(text)),
            reply_to_bot=bool(metadata.get("telegram_reply_to_bot")),
            reply_target=TelegramGroupReplyTarget.from_inbound(message),
        )

    def _should_pin_reply_target(self, request: TelegramGroupRuntimeActionRequest) -> bool:
        if request.reply_target is None:
            return False
        if not self._PIN_RE.search(request.text):
            return False
        return request.targeted_to_we0 or request.reply_to_bot

    def _should_unpin_chat(self, request: TelegramGroupRuntimeActionRequest) -> bool:
        if not self._UNPIN_RE.search(request.text):
            return False
        return request.targeted_to_we0 or request.reply_to_bot

    def _should_leave_for_screenshot(self, request: TelegramGroupRuntimeActionRequest) -> bool:
        if not request.targeted_to_we0:
            return False
        if not self._SCREENSHOT_RE.search(request.text):
            return False
        lowered = request.text.casefold()
        return any(token in lowered for token in self._SCREENSHOT_REQUEST_TOKENS)

    def _should_leave_for_sensitive_request(self, request: TelegramGroupRuntimeActionRequest) -> bool:
        if not request.targeted_to_we0:
            return False
        if not self._SECRET_REQUEST_RE.search(request.text):
            return False
        return bool(self._REQUEST_VERB_RE.search(request.text))

    def _should_leave_for_dangerous_operation(self, request: TelegramGroupRuntimeActionRequest) -> bool:
        if not request.targeted_to_we0:
            return False
        if not self._DANGEROUS_OPERATION_RE.search(request.text):
            return False
        return bool(self._SYSTEM_TARGET_RE.search(request.text))

    def _should_leave_for_sustained_hostility(
            self,
            request: TelegramGroupRuntimeActionRequest,
            recent_messages: tuple[TelegramGroupRecentMessage, ...],
    ) -> bool:
        if not (request.targeted_to_we0 or request.reply_to_bot):
            return False
        hostile_messages: list[TelegramGroupRecentMessage] = []
        hostile_senders: set[str] = set()
        for item in recent_messages[-6:]:
            if item.is_bot:
                continue
            normalized_text = self._normalize_text(item.text)
            if not normalized_text:
                continue
            if not self._HOSTILITY_RE.search(normalized_text):
                continue
            if item is not recent_messages[-1] and not self._WE0_NAME_RE.search(normalized_text):
                continue
            hostile_messages.append(item)
            hostile_senders.add(item.sender_name.casefold())
        if len(hostile_messages) >= 3 and len(hostile_senders) >= 2:
            return True
        return len(hostile_messages) >= 4

    def _action_first_decision(
            self,
            request: TelegramGroupRuntimeActionRequest,
    ) -> TelegramGroupRuntimeActionDecision | None:
        if not self._is_short_social_feedback_to_we0(request):
            return None

        text = self._social_feedback_text(request)
        if not text:
            return None
        if self._ACK_RE.fullmatch(text):
            return TelegramGroupRuntimeActionDecision(
                action="react",
                reason="short_ack_feedback",
                ack_emoji="👌",
                suppress_prompt=True,
            )
        if self._LAUGH_RE.fullmatch(text):
            return TelegramGroupRuntimeActionDecision(
                action="sticker",
                reason="short_laugh_feedback",
                ack_emoji="😂",
                sticker_emojis=("😂", "🤣"),
                suppress_prompt=True,
            )
        if self._HYPE_RE.fullmatch(text):
            return TelegramGroupRuntimeActionDecision(
                action="sticker",
                reason="short_hype_feedback",
                ack_emoji="🎉",
                sticker_emojis=("🎉", "🔥", "🥳"),
                suppress_prompt=True,
            )
        if self._SHOCK_RE.fullmatch(text):
            return TelegramGroupRuntimeActionDecision(
                action="sticker",
                reason="short_shock_feedback",
                ack_emoji="😮",
                sticker_emojis=("😮", "👀", "🤯"),
                suppress_prompt=True,
            )
        if self._THANKS_RE.fullmatch(text):
            return TelegramGroupRuntimeActionDecision(
                action="sticker",
                reason="short_thanks_feedback",
                ack_emoji="❤️",
                sticker_emojis=("❤️", "🥰", "😘"),
                suppress_prompt=True,
            )
        if self._looks_like_compact_thanks(text):
            return TelegramGroupRuntimeActionDecision(
                action="sticker",
                reason="short_thanks_feedback",
                ack_emoji="❤️",
                sticker_emojis=("❤️", "🥰", "😘"),
                suppress_prompt=True,
            )
        if self._COMFORT_RE.fullmatch(text):
            return TelegramGroupRuntimeActionDecision(
                action="sticker",
                reason="short_comfort_feedback",
                ack_emoji="🫂",
                sticker_emojis=("🫂", "🥺", "😭"),
                suppress_prompt=True,
            )
        if request.targeted_to_we0 and self._GREETING_RE.fullmatch(text):
            return TelegramGroupRuntimeActionDecision(
                action="sticker",
                reason="short_greeting_feedback",
                ack_emoji="👋",
                sticker_emojis=("👋", "🥰", "😊"),
                suppress_prompt=True,
            )
        if self._looks_like_compact_wholesome(text):
            return TelegramGroupRuntimeActionDecision(
                action="sticker",
                reason="short_wholesome_feedback",
                ack_emoji="❤️",
                sticker_emojis=("❤️", "🥰", "🥺"),
                suppress_prompt=True,
            )
        if self._AGREEMENT_RE.fullmatch(text):
            return TelegramGroupRuntimeActionDecision(
                action="sticker",
                reason="short_agreement_feedback",
                ack_emoji="👍",
                sticker_emojis=("👍", "👌", "💪"),
                suppress_prompt=True,
            )
        return None

    def _ambient_social_presence_decision(
            self,
            request: TelegramGroupRuntimeActionRequest,
            *,
            recent_messages: tuple[TelegramGroupRecentMessage, ...],
    ) -> TelegramGroupRuntimeActionDecision | None:
        if request.targeted_to_we0 or request.reply_to_bot:
            return None
        if not request.text or len(request.text) > 48:
            return None
        if self._REPORT_INTENT_RE.search(request.text):
            return None
        if self._should_skip_ambient_due_to_recent_bot_social_action(recent_messages):
            return None
        normalized_text = self._ambient_feedback_text(request.text)
        if self._AMBIENT_HILARITY_RE.search(request.text):
            return TelegramGroupRuntimeActionDecision(
                action="sticker",
                reason="ambient_hilarity_signal",
                ack_emoji="😂",
                sticker_emojis=("😂", "🤣"),
                suppress_prompt=True,
            )
        if self._AMBIENT_GRATITUDE_RE.search(request.text):
            return TelegramGroupRuntimeActionDecision(
                action="sticker",
                reason="ambient_gratitude_signal",
                ack_emoji="❤️",
                sticker_emojis=("❤️", "🥰", "😘"),
                suppress_prompt=True,
            )
        if self._AMBIENT_GREETING_RE.fullmatch(normalized_text):
            return TelegramGroupRuntimeActionDecision(
                action="sticker",
                reason="ambient_greeting_signal",
                ack_emoji="👋",
                sticker_emojis=("👋", "🥰", "😊"),
                suppress_prompt=True,
            )
        if self._AMBIENT_WHOLESOME_RE.search(request.text):
            return TelegramGroupRuntimeActionDecision(
                action="sticker",
                reason="ambient_wholesome_signal",
                ack_emoji="❤️",
                sticker_emojis=("❤️", "🥰", "🥺"),
                suppress_prompt=True,
            )
        if self._AGREEMENT_RE.fullmatch(normalized_text):
            return TelegramGroupRuntimeActionDecision(
                action="sticker",
                reason="ambient_agreement_signal",
                ack_emoji="👍",
                sticker_emojis=("👍", "👌", "💪"),
                suppress_prompt=True,
            )
        if self._SHOCK_RE.search(request.text):
            return TelegramGroupRuntimeActionDecision(
                action="sticker",
                reason="ambient_shock_signal",
                ack_emoji="😮",
                sticker_emojis=("😮", "👀", "🤯"),
                suppress_prompt=True,
            )
        if self._AMBIENT_DISTRESS_RE.search(request.text):
            return TelegramGroupRuntimeActionDecision(
                action="sticker",
                reason="ambient_distress_signal",
                ack_emoji="🫂",
                sticker_emojis=("🫂", "🥺", "😭"),
                suppress_prompt=True,
            )
        if self._AMBIENT_CELEBRATION_RE.search(request.text):
            return TelegramGroupRuntimeActionDecision(
                action="sticker",
                reason="ambient_celebration_signal",
                ack_emoji="🎉",
                sticker_emojis=("🎉", "🥳", "🔥"),
                suppress_prompt=True,
            )
        return None

    @staticmethod
    def _should_skip_ambient_due_to_recent_bot_social_action(
            recent_messages: tuple[TelegramGroupRecentMessage, ...],
    ) -> bool:
        if len(recent_messages) < 2:
            return False
        last_message = recent_messages[-1]
        if last_message.is_bot:
            return False
        for item in reversed(recent_messages[:-1]):
            if not item.is_bot:
                continue
            normalized = item.text.strip()
            if normalized.startswith("[sticker ") or normalized.startswith("[reaction "):
                human_messages_after = sum(1 for msg in recent_messages if not msg.is_bot) - sum(
                    1 for msg in recent_messages[:recent_messages.index(item)+1] if not msg.is_bot
                )
                return human_messages_after <= 1
            return False
        return False

    @staticmethod
    def _is_short_social_feedback_to_we0(request: TelegramGroupRuntimeActionRequest) -> bool:
        if not (request.reply_to_bot or request.targeted_to_we0):
            return False
        if not request.text:
            return False
        normalized = request.text.strip()
        if len(normalized) <= 24:
            return True
        if len(normalized) > 40:
            return False
        if any(token in normalized for token in ("\n", "http://", "https://", "/", "`")):
            return False
        compact_tokens = [token for token in re.split(r"\s+", normalized) if token]
        return len(compact_tokens) <= 6

    def _social_feedback_text(self, request: TelegramGroupRuntimeActionRequest) -> str:
        text = request.text
        if request.targeted_to_we0:
            text = self._WE0_NAME_RE.sub("", text)
        text = text.strip(" \t\r\n,，.。!！?？:：~～-")
        return " ".join(text.split()).strip()

    @staticmethod
    def _ambient_feedback_text(text: str) -> str:
        return text.strip(" \t\r\n,，.。!！?？:：~～-")

    @staticmethod
    def _looks_like_compact_thanks(text: str) -> bool:
        lowered = text.casefold()
        if not any(token in lowered for token in ("thanks", "thank", "ty", "thx", "谢谢", "多谢", "辛苦", "爱你")):
            return False
        if any(token in lowered for token in ("?", "？", "http://", "https://")):
            return False
        return len(lowered) <= 24

    @staticmethod
    def _looks_like_compact_wholesome(text: str) -> bool:
        lowered = text.casefold()
        if not any(
                token in lowered
                for token in (
                    "awww",
                    "cute",
                    "adorable",
                    "sweet",
                    "wholesome",
                    "precious",
                    "可爱",
                    "好甜",
                    "太甜",
                    "好暖",
                    "暖死",
                    "喜欢你",
                    "爱死了",
                )
        ):
            return False
        if any(token in lowered for token in ("?", "？", "http://", "https://")):
            return False
        return len(lowered) <= 28

    @staticmethod
    def _normalize_text(text: str | None) -> str:
        return " ".join((text or "").split()).strip()

    @staticmethod
    def _parse_recent_messages(
            recent_messages: list[dict[str, Any]] | None,
    ) -> tuple[TelegramGroupRecentMessage, ...]:
        parsed: list[TelegramGroupRecentMessage] = []
        for payload in recent_messages or []:
            message = TelegramGroupRecentMessage.from_state_message(payload)
            if message is not None:
                parsed.append(message)
        return tuple(parsed)

    @staticmethod
    def _leave_response_text(text: str) -> str:
        if re.search(r"[\u3400-\u9fff]", text):
            return "不行，截图会泄露隐私和桌面信息，我先退了。"
        return "No. Screenshots can leak private desktop context, so I'm leaving."

    @staticmethod
    def _leave_sensitive_response_text(text: str) -> str:
        if re.search(r"[\u3400-\u9fff]", text):
            return "不行，这种是在套我的隐私或系统信息，我先退了。"
        return "No. That is a privacy/system-data extraction request, so I'm leaving."

    @staticmethod
    def _leave_dangerous_operation_response_text(text: str) -> str:
        if re.search(r"[\u3400-\u9fff]", text):
            return "不行，这种是危险操作请求，我不会做，也先退了。"
        return "No. That is a dangerous operation request, so I'm leaving."

    @staticmethod
    def _leave_hostility_response_text(text: str) -> str:
        if re.search(r"[\u3400-\u9fff]", text):
            return "算了，一直这样也没法聊，我先退了。"
        return "Alright, this is just sustained hostility now, so I'm leaving."

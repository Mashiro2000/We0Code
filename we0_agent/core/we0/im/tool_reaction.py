from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from we0_agent.core.session.llm import CompletionInput, completion
from we0_agent.core.we0.im.telegram_profile_config import TelegramReactionSupport
from we0_agent.core.we0.prompts.runtime_im import We0IMRuntimePrompts
from we0_agent.core.we0.runtime.tool_model import We0ToolModelResolver


class TelegramToolReactionRequest(BaseModel):
    model_config = ConfigDict()

    project_dir: str
    tool_name: str
    user_text: str = ""
    early_response: str = ""

    def render_prompt(self) -> str:
        lines = [
            f"Tool being called: {self.tool_name[:200]}",
        ]
        user_text = self.user_text.strip()
        if user_text:
            lines.insert(0, f"User message: {user_text[:200]}")
        early_response = self.early_response.strip()
        if early_response:
            lines.insert(1 if user_text else 0, f"AI's early response: {early_response[:200]}")
        return "\n".join(lines)


class TelegramToolReactionService:
    _CLASSIFIER_MAX_TOKENS = 24

    async def pick_emoji(self, request: TelegramToolReactionRequest) -> str:
        try:
            provider_id, model_id = We0ToolModelResolver.resolve_optional(
                None,
                None,
                use_profile=True,
            )
        except Exception:
            return "🤔"

        try:
            raw = await completion(CompletionInput(
                provider_id=provider_id,
                model_id=model_id,
                system=[We0IMRuntimePrompts.tool_reaction_system_prompt()],
                messages=[{"role": "user", "content": request.render_prompt()}],
                temperature=0.0,
                max_tokens=self._CLASSIFIER_MAX_TOKENS,
            ))
        except Exception:
            return "🤔"

        emoji = self._extract_allowed_emoji(raw)
        return emoji or "🤔"

    @classmethod
    def _extract_allowed_emoji(cls, text: str) -> str | None:
        return TelegramReactionSupport.extract_supported(text)

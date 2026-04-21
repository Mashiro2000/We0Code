from __future__ import annotations

from typing import Optional

from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.provider.model_provider import model_card_manager


class We0ToolModelResolver:
    @staticmethod
    def _tool_model_raw(settings: object) -> str:
        common = getattr(settings, "common", None)
        tool_model = getattr(common, "tool_model", None) if common is not None else None
        if tool_model is None:
            tool_model = getattr(settings, "tool_model", None)
        return str(getattr(tool_model, "model", "") or "").strip()

    @staticmethod
    def _chat_default(settings: object) -> tuple[str, str] | None:
        common = getattr(settings, "common", None)
        chat = getattr(common, "chat", None) if common is not None else None
        if chat is None:
            chat = getattr(settings, "chat", None)
        default = getattr(chat, "default", None)
        provider_id = str(getattr(default, "provider", "") or "").strip()
        model_id = str(getattr(default, "model", "") or "").strip()
        if provider_id and model_id:
            return provider_id, model_id
        return None

    @staticmethod
    def resolve(project_root: str | None = None) -> tuple[str, str]:
        try:
            settings = SettingsStore.current(project_root)
            raw = We0ToolModelResolver._tool_model_raw(settings)
            if raw:
                provider_id, _, model_id = raw.partition(":")
                if provider_id.strip() and model_id.strip():
                    return provider_id.strip(), model_id.strip()
            if resolved := We0ToolModelResolver._chat_default(settings):
                return resolved
        except Exception:
            pass
        return model_card_manager.get_tier_model_ids("fast", project_root=project_root)

    @staticmethod
    def resolve_profile() -> tuple[str, str]:
        try:
            settings = SettingsStore.current_profile()
            raw = We0ToolModelResolver._tool_model_raw(settings)
            if raw:
                provider_id, _, model_id = raw.partition(":")
                if provider_id.strip() and model_id.strip():
                    return provider_id.strip(), model_id.strip()
            if resolved := We0ToolModelResolver._chat_default(settings):
                return resolved
        except Exception:
            pass
        return model_card_manager.get_tier_model_ids("fast")

    @staticmethod
    def resolve_optional(
            provider_id: Optional[str],
            model_id: Optional[str],
            *,
            project_root: str | None = None,
            use_profile: bool = False,
    ) -> tuple[str, str]:
        if provider_id and model_id:
            return provider_id, model_id
        if use_profile:
            return We0ToolModelResolver.resolve_profile()
        return We0ToolModelResolver.resolve(project_root)

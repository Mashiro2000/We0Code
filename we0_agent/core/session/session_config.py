from __future__ import annotations

from os import PathLike
from typing import Literal

from pydantic import BaseModel

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.model_card import ModelCard
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.project.project import Project
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.message import MessageModel
from we0_agent.core.session.thinking_state import get_thinking_enabled

PermissionMode = Literal["ask", "allow_once", "bypass", "reject"]
ReasoningVisibility = Literal["show", "hide"]
UsageUpdatesMode = Literal["on", "off"]


class SessionConfig(BaseModel):
    model: MessageModel
    thinking_enabled: bool = False
    permission_mode: PermissionMode = "ask"
    reasoning_visibility: ReasoningVisibility = "show"
    usage_updates: UsageUpdatesMode = "on"


class SessionProjectRootResolver:
    @staticmethod
    def resolve(
            directory: str | PathLike[str] | None,
    ) -> str | None:
        if directory is None:
            return None
        raw = str(directory).strip()
        if not raw:
            return None
        return Project.resolve_root_sync(
            raw,
            fallback_markers=(
                Constants.PathConstants.ProjectConfigDirName,
                ".git",
            ),
        )


class SessionConfigResolver:
    @staticmethod
    def has_valid_model(model: MessageModel | None) -> bool:
        return SessionConfigResolver._validated_model_or_none(model) is not None

    @staticmethod
    def resolve(
            directory: str | PathLike[str] | None = None,
            fallback_model: MessageModel | None = None,
    ) -> SessionConfig:
        project_root = SessionProjectRootResolver.resolve(directory)
        defaults = SessionConfigResolver._defaults_for_project(
            project_root=project_root,
            fallback_model=fallback_model,
        )
        return SessionConfig(
            model=defaults.model,
            thinking_enabled=defaults.thinking_enabled,
            permission_mode=defaults.permission_mode,
            reasoning_visibility=defaults.reasoning_visibility,
            usage_updates=defaults.usage_updates,
        )

    @staticmethod
    def _defaults_for_project(
            *,
            project_root: str | PathLike[str] | None,
            fallback_model: MessageModel | None = None,
    ) -> SessionConfig:
        settings = (
            SettingsStore.current()
            if project_root is None
            else SettingsStore.current(project_root)
        )
        return SessionConfig(
            model=SessionConfigResolver._default_model(
                project_root=project_root,
                fallback_model=fallback_model,
            ),
            thinking_enabled=get_thinking_enabled(project_root),
            permission_mode=settings.runtime.acp.permission_mode,
            reasoning_visibility=settings.runtime.acp.reasoning_visibility,
            usage_updates=settings.runtime.acp.usage_updates,
        )

    @staticmethod
    def _default_model(
            *,
            project_root: str | PathLike[str] | None,
            fallback_model: MessageModel | None = None,
    ) -> MessageModel:
        settings = (
            SettingsStore.current()
            if project_root is None
            else SettingsStore.current(project_root)
        )
        if settings.chat.default is not None:
            provider_id = (settings.chat.default.provider or "").strip()
            model_id = (settings.chat.default.model or "").strip()
            if provider_id and model_id:
                return MessageModel(provider_id=provider_id, model_id=model_id)
        if fallback_model is not None:
            return fallback_model
        try:
            card = model_card_manager.default_model_card(project_root=project_root)
            return SessionConfigResolver._message_model_from_card(card)
        except Exception:
            return SessionConfigResolver._first_enabled_model()

    @staticmethod
    def _first_enabled_model() -> MessageModel:
        cards = model_card_manager.get_all_models(kind="chat")
        if not cards:
            raise KeyError("no enabled chat models available")
        return SessionConfigResolver._message_model_from_card(cards[0])

    @staticmethod
    def _message_model_from_card(card: ModelCard) -> MessageModel:
        provider_id = card.provider_id or ""
        if not provider_id:
            raise KeyError(f"resolved model '{card.id}' has empty provider_id")
        return MessageModel(provider_id=provider_id, model_id=card.id)

    @staticmethod
    def _validated_model_or_none(model: MessageModel | None) -> MessageModel | None:
        if model is None:
            return None
        try:
            model_card_manager.find_model(
                model.model_id,
                model.provider_id,
                kind="chat",
            )
        except Exception:
            return None
        return model

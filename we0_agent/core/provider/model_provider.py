#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import tomllib
from os import PathLike
from pathlib import Path
from typing import Dict, Literal, Optional

from loguru import logger
from pydantic import BaseModel

from we0_agent.common.domain.entities.model_card import ModelCard, ModelKind, ProviderCard
from we0_agent.common.settings.settings import SettingsStore
_CHAT_COMPATIBLE_KINDS: frozenset[ModelKind] = frozenset({"chat", "responses", "completion"})


class ModelTier(BaseModel):
    provider_id: str
    model_id: str


class ModelTiers(BaseModel):
    fast: ModelTier
    pro: ModelTier
    max: ModelTier


class ModelCardManager(BaseModel):
    providers: Dict[str, ProviderCard]
    provider_source: Literal["static", "layered"] = "static"

    @staticmethod
    def _settings(project_root: str | PathLike[str] | None = None):
        if project_root is None:
            return SettingsStore.current()
        return SettingsStore.current(project_root)

    def find_model(
            self,
            model_id: str,
            provider_id: Optional[str] = None,
            *,
            kind: ModelKind | None = "chat",
            project_root: str | PathLike[str] | None = None,
    ) -> ModelCard:
        providers = self._providers_for_project(project_root)
        if provider_id is None:
            provider_id = self.default_provider_for_project(project_root)
        provider = providers.get(provider_id)
        if not provider or not provider.enabled:
            raise KeyError(f"provider '{provider_id}' not found or disabled")
        for model in provider.models:
            if self._matches_model(model, model_id=model_id, kind=kind):
                return model
        kind_hint = f" with kind '{kind}'" if kind is not None else ""
        raise KeyError(
            f"model '{model_id}' not found or disabled under provider '{provider_id}'{kind_hint}"
        )

    def find_model_with_fallback(
            self,
            model_id: str,
            provider_id: Optional[str] = None,
            *,
            kind: ModelKind | None = "chat",
            project_root: str | PathLike[str] | None = None,
    ) -> ModelCard:
        providers = self._providers_for_project(project_root)
        target_provider_id = provider_id or self.default_provider_for_project(project_root)
        try:
            return self.find_model(model_id, target_provider_id, kind=kind, project_root=project_root)
        except KeyError:
            pass

        enabled_providers = [
            (provider_id_, provider)
            for provider_id_, provider in providers.items()
            if provider.enabled and provider_id_ != target_provider_id
        ]
        enabled_providers.sort(key=lambda item: item[1].priority)

        for provider_id_, provider in enabled_providers:
            for model in provider.models:
                if self._matches_model(model, model_id=model_id, kind=kind):
                    return model

        kind_hint = f" with kind '{kind}'" if kind is not None else ""
        raise KeyError(
            f"model '{model_id}'{kind_hint} not found in any enabled providers "
            f"(tried: {target_provider_id} and {len(enabled_providers)} fallback providers)"
        )

    def get_tier_model_ids(
            self,
            tier: str,
            *,
            project_root: str | PathLike[str] | None = None,
    ) -> tuple[str, str]:
        key = tier.lower().strip()
        if key not in {"fast", "pro", "max"}:
            raise KeyError(f"unknown or unset model tier: {tier!r}, expected one of: fast/pro/max")
        tiers = self._settings(project_root).common.chat.tiers
        if key == "fast":
            ref_obj = tiers.fast
        elif key == "pro":
            ref_obj = tiers.pro
        else:
            ref_obj = tiers.max
        pid = ref_obj.provider if ref_obj else None
        mid = ref_obj.model if ref_obj else None
        ref = self._resolve_ref(pid, mid, project_root=project_root)
        return ref.provider_id, ref.model_id

    def resolve_model_selector(
            self,
            selector: str,
            provider_id: Optional[str] = None,
            *,
            kind: ModelKind | None = "chat",
            project_root: str | PathLike[str] | None = None,
            _visited: Optional[set[str]] = None,
    ) -> ModelCard:
        raw = (selector or "").strip()
        if not raw:
            raise KeyError("model selector is empty")

        visited = _visited or set()
        lowered = raw.lower()
        if lowered in visited:
            raise KeyError(f"cyclic model selector reference detected: {raw!r}")
        visited.add(lowered)

        if lowered in {"fast", "pro", "max"}:
            resolved_provider_id, resolved_model_id = self.get_tier_model_ids(
                lowered,
                project_root=project_root,
            )
            return self.find_model(
                resolved_model_id,
                resolved_provider_id,
                kind=kind,
                project_root=project_root,
            )

        if ":" in raw:
            pid, mid = raw.split(":", 1)
            pid, mid = pid.strip(), mid.strip()
            if pid in self._providers_for_project(project_root) and mid:
                return self.find_model(mid, pid, kind=kind, project_root=project_root)

        if "/" in raw:
            pid, mid = raw.split("/", 1)
            pid, mid = pid.strip(), mid.strip()
            if pid in self._providers_for_project(project_root) and mid:
                try:
                    return self.find_model(mid, pid, kind=kind, project_root=project_root)
                except KeyError:
                    pass

        return self.find_model_with_fallback(raw, provider_id, kind=kind, project_root=project_root)

    def resolve_model_ids(
            self,
            selector: str,
            provider_id: Optional[str] = None,
            *,
            kind: ModelKind | None = "chat",
            project_root: str | PathLike[str] | None = None,
    ) -> tuple[str, str]:
        card = self.resolve_model_selector(
            selector,
            provider_id,
            kind=kind,
            project_root=project_root,
        )
        if not card.provider_id:
            raise KeyError(f"resolved model '{card.id}' has empty provider_id")
        return card.provider_id, card.id

    def default_model_card(
            self,
            *,
            project_root: str | PathLike[str] | None = None,
    ) -> ModelCard:
        ref = self._default_ref(project_root=project_root)
        return self.find_model(ref.model_id, ref.provider_id, kind="chat", project_root=project_root)

    def get_active_provider(self, provider_id: Optional[str] = None) -> ProviderCard:
        return self.get_active_provider_for_project(provider_id)

    def get_active_provider_for_project(
            self,
            provider_id: Optional[str] = None,
            project_root: str | PathLike[str] | None = None,
    ) -> ProviderCard:
        providers = self._providers_for_project(project_root)
        if provider_id is None:
            provider_id = self.default_provider_for_project(project_root)
        provider = providers.get(provider_id)
        if not provider or not provider.enabled:
            raise KeyError(f"provider '{provider_id}' not found or disabled")
        return provider

    def get_all_models(
            self,
            provider_id: Optional[str] = None,
            *,
            kind: ModelKind | None = "chat",
            project_root: str | PathLike[str] | None = None,
    ) -> list[ModelCard]:
        providers = self._providers_for_project(project_root)
        if provider_id is not None:
            provider = providers.get(provider_id)
            if not provider or not provider.enabled:
                raise KeyError(f"provider '{provider_id}' not found or disabled")
            return [
                model for model in provider.models
                if self._matches_model(model, kind=kind)
            ]

        all_models: list[ModelCard] = []
        enabled_providers = [
            (provider_id_, provider)
            for provider_id_, provider in providers.items()
            if provider.enabled
        ]
        enabled_providers.sort(key=lambda item: item[1].priority)

        for _, provider in enabled_providers:
            all_models.extend([
                model for model in provider.models
                if self._matches_model(model, kind=kind)
            ])

        return all_models

    def format_models_for_prompt(self) -> str:
        models = self.get_all_models(kind="chat")
        if not models:
            return "None available"
        return "\n".join(
            f"- {model.id}: {model.description} [provider: {model.provider_id}]"
            for model in models
        )

    def reload_from_toml(self, path: str | Path) -> ModelCardManager:
        fresh = self.parse_toml(path)
        self.providers = fresh.providers
        self.provider_source = "static"
        return self

    def reload_from_shared_config(self) -> bool:
        """Re-read layered settings.json providers config and update providers in place.

        Returns True if shared config was loaded, False if fallback is needed.
        """
        from we0_agent.core.provider.shared_config import (
            ProviderConfigStore,
            ProviderRuntimeStore,
        )

        ProviderConfigStore.clear_cache()
        ProviderRuntimeStore.clear_cache()
        shared = ProviderRuntimeStore.load()
        if shared is None:
            return False
        self.providers = shared
        self.provider_source = "layered"
        logger.info("reloaded {} providers from shared config", len(shared))
        return True

    @property
    def default_provider(self) -> str:
        return self.default_provider_for_project()

    @property
    def default_model(self) -> str:
        return self.default_model_for_project()

    def default_provider_for_project(
            self,
            project_root: str | PathLike[str] | None = None,
    ) -> str:
        return self._default_ref(project_root=project_root).provider_id

    def default_model_for_project(
            self,
            project_root: str | PathLike[str] | None = None,
    ) -> str:
        return self._default_ref(project_root=project_root).model_id

    @classmethod
    def parse_toml(cls, path: str | Path) -> ModelCardManager:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
        return cls.model_validate({
            "providers": data.get("providers", {}),
            "provider_source": "static",
        })

    def _default_ref(
            self,
            *,
            project_root: str | PathLike[str] | None = None,
    ) -> ModelTier:
        ref_obj = self._settings(project_root).common.chat.default
        pid = ref_obj.provider if ref_obj else None
        mid = ref_obj.model if ref_obj else None
        return self._resolve_ref(pid, mid, project_root=project_root)

    def _resolve_ref(
            self,
            provider_id: str | None,
            model_id: str | None,
            *,
            project_root: str | PathLike[str] | None = None,
    ) -> ModelTier:
        if provider_id and model_id and self._has_enabled_model(
                provider_id,
                model_id,
                kind="chat",
                project_root=project_root,
        ):
            return ModelTier(provider_id=provider_id, model_id=model_id)
        if self._settings(project_root).common.chat.on_missing == "error":
            if provider_id or model_id:
                raise KeyError(
                    f"configured model is unavailable: provider={provider_id!r}, model={model_id!r}"
                )
            raise KeyError("configured model is missing from config")
        return self._first_enabled_ref(project_root=project_root)

    def _first_enabled_ref(
            self,
            *,
            project_root: str | PathLike[str] | None = None,
    ) -> ModelTier:
        providers = self._providers_for_project(project_root)
        enabled_providers = [
            provider for provider in providers.values() if provider.enabled
        ]
        enabled_providers.sort(key=lambda provider: provider.priority)
        for provider in enabled_providers:
            for model in provider.models:
                if self._matches_model(model, kind="chat"):
                    return ModelTier(provider_id=provider.id, model_id=model.id)
        raise KeyError("no enabled models available")

    def _has_enabled_model(
            self,
            provider_id: str,
            model_id: str,
            *,
            kind: ModelKind | None = "chat",
            project_root: str | PathLike[str] | None = None,
    ) -> bool:
        provider = self._providers_for_project(project_root).get(provider_id)
        if not provider or not provider.enabled:
            return False
        return any(
            self._matches_model(model, model_id=model_id, kind=kind)
            for model in provider.models
        )

    def _providers_for_project(
            self,
            project_root: str | PathLike[str] | None = None,
    ) -> Dict[str, ProviderCard]:
        if self.provider_source != "layered":
            return self.providers
        from we0_agent.core.provider.shared_config import ProviderRuntimeStore

        loaded = ProviderRuntimeStore.load(project_root)
        if loaded is None:
            return {}
        self.providers = loaded
        return loaded

    @staticmethod
    def _matches_model(
            model: ModelCard,
            *,
            model_id: str | None = None,
            kind: ModelKind | None = "chat",
    ) -> bool:
        if not model.enabled:
            return False
        if model_id is not None and model.id != model_id:
            return False
        if kind is not None:
            resolved_kind = model.get_mode()
            if resolved_kind is None:
                return kind == "chat"
            if kind == "chat":
                return resolved_kind in _CHAT_COMPATIBLE_KINDS
            if resolved_kind != kind:
                return False
        return True


def _init_model_card_manager() -> ModelCardManager:
    from we0_agent.core.provider.shared_config import ProviderRuntimeStore

    shared = ProviderRuntimeStore.load()
    if shared is not None:
        logger.info("loaded {} providers from shared config", len(shared))
        return ModelCardManager(providers=shared, provider_source="layered")
    logger.warning("no enabled providers in shared config, model_card_manager is empty")
    return ModelCardManager(providers={}, provider_source="layered")


model_card_manager: ModelCardManager = _init_model_card_manager()

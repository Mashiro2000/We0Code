from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any, Literal, cast

from loguru import logger
from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.common.domain.entities.model_card import (
    ModelFeature,
    ModelKind,
    ModelRequestOptions,
    clear_model_info_cache,
)
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.config.layered_config import LayeredConfigHelper
from we0_agent.core.provider.provider_model_discovery import (
    ProviderModelDiscoveryRequest,
    ProviderModelDiscoveryService,
)
from we0_agent.core.provider.shared_config import (
    ProviderConfigNormalizer,
    ProviderConfigRegistry,
    ProviderConfigStore,
    ProviderRuntimeBuilder,
    ProviderRuntimeStore,
)

ProviderConfigScope = Literal["user", "project"]
MODEL_KIND_CHOICES: tuple[ModelKind, ...] = (
    "completion",
    "embedding",
    "image_generation",
    "chat",
    "audio_transcription",
    "audio_speech",
    "audio_generation",
    "responses",
)


class ProviderSummaryItem(BaseModel):
    provider_id: str
    enabled: bool
    source_scope: ProviderConfigScope
    family: str
    api_base: str | None = None
    api_key: str | None = None
    auth_style: Literal["x_api_key", "bearer"] | None = None
    resolved_api_base: str | None = None
    models: tuple["ProviderModelSummaryItem", ...] = ()

    @property
    def model_ids(self) -> tuple[str, ...]:
        return tuple(model.model_id for model in self.models)


class ProviderModelSummaryItem(BaseModel):
    model_id: str
    enabled: bool = True
    features: tuple[ModelFeature, ...] | None = None
    model_options: ModelRequestOptions = Field(default_factory=ModelRequestOptions)
    mode: ModelKind | None = None
    max_tokens: int | None = None
    context_window: int | None = None


class ProviderMutationResult(BaseModel):
    message: str
    provider_id: str
    scope: ProviderConfigScope
    path: str


class ProviderConfigService:
    @staticmethod
    def is_effectively_enabled(
        enabled: bool,
        provider_id: str,
        family: str,
        api_base: str | None,
        models: tuple[ProviderModelSummaryItem, ...] | list[ProviderModelSummaryItem],
    ) -> bool:
        return (
            bool(enabled)
            and ProviderConfigService.has_runtime_endpoint(provider_id, family, api_base)
            and any(model.enabled for model in models)
        )

    @staticmethod
    def summary(
        project_root: str | None = None,
        *,
        scope: ProviderConfigScope | None = "user",
    ) -> list[ProviderSummaryItem]:
        if scope is None:
            registry = ProviderConfigStore.load(project_root)
        else:
            payload = ProviderConfigService._load_scope_payload(scope, project_root)
            registry = ProviderConfigRegistry.from_payload(
                ProviderConfigService._providers_section(payload, create=False)
            )
        items: list[ProviderSummaryItem] = []
        for provider_id, entry in sorted(registry.providers.items(), key=lambda item: item[0]):
            models = tuple(
                ProviderModelSummaryItem(
                    model_id=model.id,
                    enabled=model.enabled is not False,
                    features=None if model.features is None else tuple(model.features),
                    model_options=model.to_model_options(),
                    mode=model.mode,
                    max_tokens=model.max_tokens,
                    context_window=model.context_window,
                )
                for model in entry.models
            )
            items.append(
                ProviderSummaryItem(
                    provider_id=provider_id,
                    enabled=entry.enabled,
                    source_scope=scope or ProviderConfigService.preferred_scope(provider_id, project_root),
                    family=ProviderRuntimeBuilder.resolve_family(provider_id, entry.family),
                    api_base=(entry.api_base or "").strip() or None,
                    api_key=(
                        entry.api_key.get_secret_value().strip()
                        if entry.api_key is not None
                        else None
                    ),
                    auth_style=entry.auth_style,
                    resolved_api_base=ProviderConfigService.resolve_api_base(
                        provider_id,
                        ProviderRuntimeBuilder.resolve_family(provider_id, entry.family),
                        (entry.api_base or "").strip() or None,
                    ),
                    models=models,
                )
            )
        return items

    @staticmethod
    def format_summary(
        project_root: str | None = None,
        *,
        scope: ProviderConfigScope | None = "user",
    ) -> str:
        items = ProviderConfigService.summary(project_root, scope=scope)
        if not items:
            return "No providers configured."

        lines = ["Configured providers:"]
        for item in items:
            status = (
                "enabled"
                if ProviderConfigService.is_effectively_enabled(
                    item.enabled,
                    item.provider_id,
                    item.family,
                    item.api_base or item.resolved_api_base,
                    item.models,
                )
                else "disabled"
            )
            base_value = item.api_base
            base = f" · base={base_value}" if base_value else ""
            lines.append(
                f"- {item.provider_id} [{status}] [scope: {item.source_scope}] [family: {item.family}]"
                f" [models: {len(item.model_ids)}]{base}"
            )
            if item.model_ids:
                lines.append(f"  models: {', '.join(item.model_ids)}")
        return "\n".join(lines)

    @staticmethod
    def referenced_model_ids(
        provider_id: str,
        *,
        project_root: str | None = None,
    ) -> set[str]:
        provider_key = ProviderConfigService._require_provider_id(provider_id)
        settings = SettingsStore.current(project_root)
        model_ids: set[str] = set()

        def _remember(ref_provider_id: str | None, ref_model_id: str | None) -> None:
            provider_value = str(ref_provider_id or "").strip()
            model_value = str(ref_model_id or "").strip()
            if provider_value == provider_key and model_value:
                model_ids.add(model_value)

        default_ref = settings.common.chat.default
        if default_ref is not None:
            _remember(default_ref.provider, default_ref.model)

        tiers = settings.common.chat.tiers
        for tier_ref in (tiers.fast, tiers.pro, tiers.max):
            if tier_ref is not None:
                _remember(tier_ref.provider, tier_ref.model)
        return model_ids

    @staticmethod
    def _fetched_model_entry(
        existing: Mapping[str, object] | None,
        model_id: str,
        *,
        referenced_model_ids: set[str],
    ) -> dict[str, object]:
        entry: dict[str, object] = (
            deepcopy(dict(existing))
            if existing is not None
            else {"id": model_id}
        )
        if model_id in referenced_model_ids:
            entry.pop("enabled", None)
            return entry
        if existing is None:
            entry["enabled"] = False
        return entry

    @staticmethod
    def create_provider(
        provider_id: str,
        *,
        family: str | None = None,
        api_base: str | None = None,
        scope: ProviderConfigScope = "user",
        project_root: str | None = None,
    ) -> ProviderMutationResult:
        provider_key = ProviderConfigService._require_provider_id(provider_id)
        payload = ProviderConfigService._load_scope_payload(scope, project_root)
        providers = ProviderConfigService._providers_section(payload, create=True)
        if provider_key in providers:
            raise ValueError(f'Provider "{provider_key}" already exists in {scope} config')

        entry: dict[str, object] = {
            "enabled": True,
            "models": [],
        }
        if family:
            entry["family"] = family.strip()
        if api_base:
            entry["api_base"] = api_base.strip()
        providers[provider_key] = entry
        path = ProviderConfigService._save_scope_payload(scope, payload, project_root)
        ProviderConfigService.clear_caches()
        return ProviderMutationResult(
            message=f'Created provider "{provider_key}" in {scope} config',
            provider_id=provider_key,
            scope=scope,
            path=str(path),
        )

    @staticmethod
    def delete_provider(
        provider_id: str,
        *,
        scope: ProviderConfigScope | None = None,
        project_root: str | None = None,
    ) -> ProviderMutationResult:
        provider_key = ProviderConfigService._require_provider_id(provider_id)
        target_scope = scope or ProviderConfigService.preferred_scope(provider_key, project_root)
        payload = ProviderConfigService._load_scope_payload(target_scope, project_root)
        providers = ProviderConfigService._providers_section(payload, create=False)
        if provider_key not in providers:
            raise ValueError(f'Provider "{provider_key}" does not exist in {target_scope} config')
        providers.pop(provider_key, None)
        if not providers:
            LayeredConfigHelper.write_named_section_to_payload(
                payload,
                Constants.PathConstants.providers_section_name,
                None,
            )
        path = ProviderConfigService._save_scope_payload(target_scope, payload, project_root)
        ProviderConfigService.clear_caches()
        return ProviderMutationResult(
            message=f'Deleted provider "{provider_key}" from {target_scope} config',
            provider_id=provider_key,
            scope=target_scope,
            path=str(path),
        )

    @staticmethod
    def set_enabled(
        provider_id: str,
        enabled: bool,
        *,
        scope: ProviderConfigScope | None = None,
        project_root: str | None = None,
    ) -> ProviderMutationResult:
        provider_key = ProviderConfigService._require_provider_id(provider_id)
        target_scope = scope or ProviderConfigService.preferred_scope(provider_key, project_root)
        payload = ProviderConfigService._load_scope_payload(target_scope, project_root)
        provider = ProviderConfigService._provider_entry(
            payload,
            provider_key,
            create=False,
            scope=target_scope,
        )
        provider["enabled"] = bool(enabled)
        path = ProviderConfigService._save_scope_payload(target_scope, payload, project_root)
        ProviderConfigService.clear_caches()
        verb = "Enabled" if enabled else "Disabled"
        return ProviderMutationResult(
            message=f'{verb} provider "{provider_key}" in {target_scope} config',
            provider_id=provider_key,
            scope=target_scope,
            path=str(path),
        )

    @staticmethod
    def set_provider_field(
        provider_id: str,
        field_name: str,
        value: str,
        *,
        scope: ProviderConfigScope | None = None,
        project_root: str | None = None,
    ) -> ProviderMutationResult:
        provider_key = ProviderConfigService._require_provider_id(provider_id)
        target_scope = scope or ProviderConfigService.preferred_scope(provider_key, project_root)
        payload = ProviderConfigService._load_scope_payload(target_scope, project_root)
        provider = ProviderConfigService._provider_entry(
            payload,
            provider_key,
            create=False,
            scope=target_scope,
        )

        normalized_field = field_name.strip().lower()
        if normalized_field not in {"name", "api_key", "api_base", "family", "auth_style"}:
            raise ValueError("field must be one of: name, api_key, api_base, family, auth_style")

        stripped = value.strip()
        provider[normalized_field] = stripped or None
        path = ProviderConfigService._save_scope_payload(target_scope, payload, project_root)
        ProviderConfigService.clear_caches()
        return ProviderMutationResult(
            message=(
                f'Set {normalized_field} for provider "{provider_key}" '
                f'in {target_scope} config'
            ),
            provider_id=provider_key,
            scope=target_scope,
            path=str(path),
        )

    @staticmethod
    def add_model(
        provider_id: str,
        model_id: str,
        *,
        scope: ProviderConfigScope | None = None,
        project_root: str | None = None,
    ) -> ProviderMutationResult:
        provider_key = ProviderConfigService._require_provider_id(provider_id)
        target_scope = scope or ProviderConfigService.preferred_scope(provider_key, project_root)
        payload = ProviderConfigService._load_scope_payload(target_scope, project_root)
        provider = ProviderConfigService._provider_entry(
            payload,
            provider_key,
            create=False,
            scope=target_scope,
        )
        model_key = ProviderConfigService._require_model_id(model_id)
        models = ProviderConfigService._normalized_models(provider)
        if any(str(item.get("id") or "").strip() == model_key for item in models):
            raise ValueError(f'Model "{model_key}" already exists under provider "{provider_key}"')
        models.append({"id": model_key})
        provider["models"] = models
        path = ProviderConfigService._save_scope_payload(target_scope, payload, project_root)
        ProviderConfigService.clear_caches()
        return ProviderMutationResult(
            message=f'Added model "{model_key}" to provider "{provider_key}" in {target_scope} config',
            provider_id=provider_key,
            scope=target_scope,
            path=str(path),
        )

    @staticmethod
    def remove_model(
        provider_id: str,
        model_id: str,
        *,
        scope: ProviderConfigScope | None = None,
        project_root: str | None = None,
    ) -> ProviderMutationResult:
        provider_key = ProviderConfigService._require_provider_id(provider_id)
        model_key = ProviderConfigService._require_model_id(model_id)
        target_scope = scope or ProviderConfigService.preferred_scope(provider_key, project_root)
        payload = ProviderConfigService._load_scope_payload(target_scope, project_root)
        provider = ProviderConfigService._provider_entry(
            payload,
            provider_key,
            create=False,
            scope=target_scope,
        )
        models = [
            item
            for item in ProviderConfigService._normalized_models(provider)
            if str(item.get("id") or "").strip() != model_key
        ]
        provider["models"] = models
        path = ProviderConfigService._save_scope_payload(target_scope, payload, project_root)
        ProviderConfigService.clear_caches()
        return ProviderMutationResult(
            message=f'Removed model "{model_key}" from provider "{provider_key}" in {target_scope} config',
            provider_id=provider_key,
            scope=target_scope,
            path=str(path),
        )

    @staticmethod
    def clear_models(
        provider_id: str,
        *,
        scope: ProviderConfigScope | None = None,
        project_root: str | None = None,
    ) -> ProviderMutationResult:
        provider_key = ProviderConfigService._require_provider_id(provider_id)
        target_scope = scope or ProviderConfigService.preferred_scope(provider_key, project_root)
        payload = ProviderConfigService._load_scope_payload(target_scope, project_root)
        provider = ProviderConfigService._provider_entry(
            payload,
            provider_key,
            create=False,
            scope=target_scope,
        )
        provider["models"] = []
        path = ProviderConfigService._save_scope_payload(target_scope, payload, project_root)
        ProviderConfigService.clear_caches()
        return ProviderMutationResult(
            message=f'Cleared models for provider "{provider_key}" in {target_scope} config',
            provider_id=provider_key,
            scope=target_scope,
            path=str(path),
        )

    @staticmethod
    def replace_models(
        provider_id: str,
        model_ids: list[str] | tuple[str, ...],
        *,
        scope: ProviderConfigScope | None = None,
        project_root: str | None = None,
    ) -> ProviderMutationResult:
        provider_key = ProviderConfigService._require_provider_id(provider_id)
        target_scope = scope or ProviderConfigService.preferred_scope(provider_key, project_root)
        payload = ProviderConfigService._load_scope_payload(target_scope, project_root)
        provider = ProviderConfigService._provider_entry(
            payload,
            provider_key,
            create=False,
            scope=target_scope,
        )
        existing_models = ProviderConfigService._normalized_models(provider)
        existing_by_id = {
            str(item.get("id") or "").strip(): item
            for item in existing_models
            if str(item.get("id") or "").strip()
        }
        ordered_ids: list[str] = []
        seen: set[str] = set()
        for raw_model_id in model_ids:
            model_id = ProviderConfigService._require_model_id(raw_model_id)
            if model_id in seen:
                continue
            seen.add(model_id)
            ordered_ids.append(model_id)
        provider["models"] = [
            deepcopy(existing_by_id.get(model_id, {"id": model_id}))
            for model_id in ordered_ids
        ]
        path = ProviderConfigService._save_scope_payload(target_scope, payload, project_root)
        ProviderConfigService.clear_caches()
        return ProviderMutationResult(
            message=f'Saved {len(ordered_ids)} models for provider "{provider_key}" in {target_scope} config',
            provider_id=provider_key,
            scope=target_scope,
            path=str(path),
        )

    @staticmethod
    def set_model_enabled(
        provider_id: str,
        model_id: str,
        enabled: bool,
        *,
        scope: ProviderConfigScope | None = None,
        project_root: str | None = None,
    ) -> ProviderMutationResult:
        provider_key = ProviderConfigService._require_provider_id(provider_id)
        model_key = ProviderConfigService._require_model_id(model_id)
        target_scope = scope or ProviderConfigService.preferred_scope(provider_key, project_root)
        payload = ProviderConfigService._load_scope_payload(target_scope, project_root)
        provider = ProviderConfigService._provider_entry(
            payload,
            provider_key,
            create=False,
            scope=target_scope,
        )

        models = ProviderConfigService._normalized_models(provider)
        found = False
        for item in models:
            current_model_id = str(item.get("id") or "").strip()
            if current_model_id != model_key:
                continue
            found = True
            if enabled:
                item.pop("enabled", None)
            else:
                item["enabled"] = False
            break
        if not found:
            models.append({"id": model_key, "enabled": False} if not enabled else {"id": model_key})

        provider["models"] = models
        path = ProviderConfigService._save_scope_payload(target_scope, payload, project_root)
        ProviderConfigService.clear_caches()
        verb = "Enabled" if enabled else "Disabled"
        return ProviderMutationResult(
            message=f'{verb} model "{model_key}" for provider "{provider_key}" in {target_scope} config',
            provider_id=provider_key,
            scope=target_scope,
            path=str(path),
        )

    @staticmethod
    def set_model_features(
        provider_id: str,
        model_id: str,
        features: list[ModelFeature] | tuple[ModelFeature, ...],
        *,
        scope: ProviderConfigScope | None = None,
        project_root: str | None = None,
    ) -> ProviderMutationResult:
        provider_key = ProviderConfigService._require_provider_id(provider_id)
        model_key = ProviderConfigService._require_model_id(model_id)
        target_scope = scope or ProviderConfigService.preferred_scope(provider_key, project_root)
        payload = ProviderConfigService._load_scope_payload(target_scope, project_root)
        provider = ProviderConfigService._provider_entry(
            payload,
            provider_key,
            create=False,
            scope=target_scope,
        )

        normalized_features: list[str] = []
        for feature in features:
            value = str(feature).strip()
            if value and value not in normalized_features:
                normalized_features.append(value)

        models = ProviderConfigService._normalized_models(provider)
        found = False
        for item in models:
            current_model_id = str(item.get("id") or "").strip()
            if current_model_id != model_key:
                continue
            found = True
            item["features"] = normalized_features
            break
        if not found:
            models.append({"id": model_key, "features": normalized_features})

        provider["models"] = models
        path = ProviderConfigService._save_scope_payload(target_scope, payload, project_root)
        ProviderConfigService.clear_caches()
        return ProviderMutationResult(
            message=(
                f'Set features for model "{model_key}" under provider '
                f'"{provider_key}" in {target_scope} config'
            ),
            provider_id=provider_key,
            scope=target_scope,
            path=str(path),
        )

    @staticmethod
    def set_model_mode(
        provider_id: str,
        model_id: str,
        mode: ModelKind | None,
        *,
        scope: ProviderConfigScope | None = None,
        project_root: str | None = None,
    ) -> ProviderMutationResult:
        provider_key = ProviderConfigService._require_provider_id(provider_id)
        model_key = ProviderConfigService._require_model_id(model_id)
        target_scope = scope or ProviderConfigService.preferred_scope(provider_key, project_root)
        payload = ProviderConfigService._load_scope_payload(target_scope, project_root)
        provider = ProviderConfigService._provider_entry(
            payload,
            provider_key,
            create=False,
            scope=target_scope,
        )

        normalized_mode = (mode or "").strip()
        if normalized_mode and normalized_mode not in MODEL_KIND_CHOICES:
            raise ValueError(
                "mode must be one of: " + ", ".join(MODEL_KIND_CHOICES)
            )

        models = ProviderConfigService._normalized_models(provider)
        found = False
        for item in models:
            current_model_id = str(item.get("id") or "").strip()
            if current_model_id != model_key:
                continue
            found = True
            if normalized_mode:
                item["mode"] = normalized_mode
            else:
                item.pop("mode", None)
            break
        if not found:
            new_item: dict[str, object] = {"id": model_key}
            if normalized_mode:
                new_item["mode"] = normalized_mode
            models.append(new_item)

        provider["models"] = models
        path = ProviderConfigService._save_scope_payload(target_scope, payload, project_root)
        ProviderConfigService.clear_caches()
        if normalized_mode:
            message = (
                f'Set mode to "{normalized_mode}" for model "{model_key}" '
                f'under provider "{provider_key}" in {target_scope} config'
            )
        else:
            message = (
                f'Cleared mode for model "{model_key}" '
                f'under provider "{provider_key}" in {target_scope} config'
            )
        return ProviderMutationResult(
            message=message,
            provider_id=provider_key,
            scope=target_scope,
            path=str(path),
        )

    @staticmethod
    def fetch_model_ids(
        provider_id: str,
        *,
        scope: ProviderConfigScope | None = None,
        project_root: str | None = None,
    ) -> tuple[str, ...]:
        provider_key = ProviderConfigService._require_provider_id(provider_id)
        if scope is None:
            registry = ProviderConfigStore.load(project_root)
        else:
            payload = ProviderConfigService._load_scope_payload(scope, project_root)
            registry = ProviderConfigRegistry.from_payload(
                ProviderConfigService._providers_section(payload, create=False)
            )
        effective = registry.providers.get(provider_key)
        if effective is None:
            raise ValueError(f'Provider "{provider_key}" is not configured')

        family = ProviderRuntimeBuilder.resolve_family(provider_key, effective.family)
        api_key = (
            effective.api_key.get_secret_value().strip()
            if effective.api_key is not None
            else ""
        )
        api_base = ProviderConfigService.resolve_api_base(
            provider_key,
            family,
            (effective.api_base or "").strip() or None,
        )
        return ProviderModelDiscoveryService.fetch_model_ids(
            ProviderModelDiscoveryRequest(
                provider_id=provider_key,
                family=family,
                api_base=api_base,
                api_key=api_key or None,
                auth_style=effective.auth_style,
            )
        )

    @staticmethod
    def resolve_api_base(
        provider_id: str,
        family: str,
        api_base: str | None,
    ) -> str | None:
        return ProviderModelDiscoveryService.resolve_api_base(
            provider_id,
            family,
            api_base,
        )

    @staticmethod
    def has_runtime_endpoint(
        provider_id: str,
        family: str,
        api_base: str | None,
    ) -> bool:
        return ProviderModelDiscoveryService.has_runtime_endpoint(
            provider_id,
            family,
            api_base,
        )

    @staticmethod
    def uses_litellm_managed_runtime_api_base(
        provider_id: str,
        family: str,
        api_base: str | None,
    ) -> bool:
        return ProviderModelDiscoveryService.uses_litellm_managed_runtime_api_base(
            provider_id,
            family,
            api_base,
        )

    @staticmethod
    def credentials_managed_by_litellm(
        provider_id: str,
        family: str,
    ) -> bool:
        return ProviderModelDiscoveryService.credentials_managed_by_litellm(
            provider_id,
            family,
        )

    @staticmethod
    def fetch_models(
        provider_id: str,
        *,
        scope: ProviderConfigScope | None = None,
        project_root: str | None = None,
    ) -> ProviderMutationResult:
        provider_key = ProviderConfigService._require_provider_id(provider_id)
        fetched_ids = tuple(
            ProviderConfigService.fetch_model_ids(
                provider_key,
                scope=scope,
                project_root=project_root,
            )
        )
        target_scope = scope or ProviderConfigService.preferred_scope(provider_key, project_root)
        if len(fetched_ids) == 0:
            logger.warning(
                'provider "{}" fetch_models returned 0 models (scope={}, project_root={})',
                provider_key,
                target_scope,
                project_root,
            )
        payload = ProviderConfigService._load_scope_payload(target_scope, project_root)
        provider = ProviderConfigService._provider_entry(
            payload,
            provider_key,
            create=False,
            scope=target_scope,
        )
        existing_models = ProviderConfigService._normalized_models(provider)
        existing_by_id = {
            str(item.get("id") or "").strip(): item
            for item in existing_models
            if str(item.get("id") or "").strip()
        }
        referenced_model_ids = ProviderConfigService.referenced_model_ids(
            provider_key,
            project_root=project_root,
        )
        provider["models"] = [
            ProviderConfigService._fetched_model_entry(
                existing_by_id.get(model_id),
                model_id,
                referenced_model_ids=referenced_model_ids,
            )
            for model_id in fetched_ids
        ]
        path = ProviderConfigService._save_scope_payload(target_scope, payload, project_root)
        ProviderConfigService.clear_caches()
        result = ProviderMutationResult(
            message="",
            provider_id=provider_key,
            scope=target_scope,
            path=str(path),
        )
        result.message = (
            f'Fetched {len(fetched_ids)} models for provider "{provider_key}" '
            f'into {result.scope} config'
        )
        return result

    @staticmethod
    def preferred_scope(
        provider_id: str,
        project_root: str | None = None,
    ) -> ProviderConfigScope:
        provider_key = ProviderConfigService._require_provider_id(provider_id)
        if project_root is not None:
            project_payload = LayeredConfigHelper.load_json_object(
                LayeredConfigHelper.project_settings_path(project_root)
            )
            project_providers = ProviderConfigService._providers_section(project_payload, create=False)
            if provider_key in project_providers:
                return "project"
        return "user"

    @staticmethod
    def clear_caches() -> None:
        clear_model_info_cache()
        ProviderConfigStore.clear_cache()
        ProviderRuntimeStore.clear_cache()

    @staticmethod
    def _provider_entry(
        payload: dict[str, object],
        provider_id: str,
        *,
        create: bool,
        scope: ProviderConfigScope,
    ) -> dict[str, object]:
        providers = ProviderConfigService._providers_section(payload, create=create)
        raw = providers.get(provider_id)
        if raw is None:
            if not create:
                raise ValueError(f'Provider "{provider_id}" does not exist in {scope} config')
            provider: dict[str, object] = {"enabled": True, "models": []}
            providers[provider_id] = provider
            return provider
        if not isinstance(raw, Mapping):
            raise ValueError(f'Provider "{provider_id}" must be a JSON object')
        normalized = ProviderConfigService._normalize_provider_mapping(
            cast(Mapping[str, object], raw),
            provider_id=provider_id,
        )
        providers[provider_id] = normalized
        return normalized

    @staticmethod
    def _providers_section(
        payload: dict[str, object],
        *,
        create: bool,
    ) -> dict[str, object]:
        mapping = LayeredConfigHelper.ensure_named_mapping_in_payload(
            payload,
            Constants.PathConstants.providers_section_name,
            create=create,
        )
        return mapping

    @staticmethod
    def _normalized_models(provider: Mapping[str, object]) -> list[dict[str, object]]:
        return ProviderConfigNormalizer.normalize_model_entries(provider.get("models"))

    @staticmethod
    def _normalize_provider_mapping(
        raw: Mapping[str, object],
        *,
        provider_id: str | None = None,
    ) -> dict[str, object]:
        return ProviderConfigNormalizer.normalize_provider_mapping(
            raw,
            provider_id=provider_id,
        )

    @staticmethod
    def _load_scope_payload(
        scope: ProviderConfigScope,
        project_root: str | None,
    ) -> dict[str, object]:
        return LayeredConfigHelper.load_json_object(
            ProviderConfigService._scope_path(scope, project_root)
        )

    @staticmethod
    def _save_scope_payload(
        scope: ProviderConfigScope,
        payload: dict[str, object],
        project_root: str | None,
    ) -> Path:
        return LayeredConfigHelper.save_json_value(
            ProviderConfigService._scope_path(scope, project_root),
            payload,
        )

    @staticmethod
    def _scope_path(
        scope: ProviderConfigScope,
        project_root: str | None,
    ) -> Path:
        if scope == "user":
            return LayeredConfigHelper.user_settings_path()
        if project_root is None:
            raise ValueError("project scope requires an active project")
        return LayeredConfigHelper.project_settings_path(project_root)

    @staticmethod
    def _require_provider_id(provider_id: str) -> str:
        value = provider_id.strip()
        if not value:
            raise ValueError("provider id is empty")
        return value

    @staticmethod
    def _require_model_id(model_id: str) -> str:
        value = model_id.strip()
        if not value:
            raise ValueError("model id is empty")
        return value

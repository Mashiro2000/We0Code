from __future__ import annotations

from collections.abc import Mapping
from typing import Literal, cast

import httpx
from litellm import get_valid_models
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

ProviderModelDiscoverySource = Literal[
    "models_api",
    "anthropic_models_api",
    "litellm",
    "none",
]
ProviderRuntimeEndpointSource = Literal[
    "builtin_default",
    "litellm_managed",
]
ProviderAuthMode = Literal["api_key", "oauth", "ambient", "none"]
DiscoveryProtocol = Literal[
    "openai_models",
    "anthropic_models",
    "gemini_models",
    "litellm_catalog",
]
DiscoveryAuthScheme = Literal["bearer", "anthropic", "none"]

_ANTHROPIC_VERSION = "2023-06-01"
_OPENAI_DEFAULT_API_BASE = "https://api.openai.com/v1"
_ANTHROPIC_DEFAULT_API_BASE = "https://api.anthropic.com"
_DEEPSEEK_DEFAULT_API_BASE = "https://api.deepseek.com"
_GROQ_DEFAULT_API_BASE = "https://api.groq.com/openai/v1"
_XAI_DEFAULT_API_BASE = "https://api.x.ai/v1"
_MISTRAL_DEFAULT_API_BASE = "https://api.mistral.ai/v1"
_OPENROUTER_DEFAULT_API_BASE = "https://openrouter.ai/api/v1"
_SILICONFLOW_DEFAULT_API_BASE = "https://api.siliconflow.cn/v1"
_OLLAMA_DEFAULT_API_BASE = "http://localhost:11434"
_LM_STUDIO_DEFAULT_API_BASE = "http://localhost:1234/v1"
_VLLM_DEFAULT_API_BASE = "http://localhost:8000/v1"


def _default_auth_modes() -> list[ProviderAuthMode]:
    return ["api_key"]


class ProviderRuntimeProfile(BaseModel):
    model_config = ConfigDict(frozen=True)

    family: str
    endpoint_source: ProviderRuntimeEndpointSource
    auth_modes: list[ProviderAuthMode] = Field(default_factory=_default_auth_modes)
    default_api_base: str | None = None
    credentials_managed_by_litellm: bool = True

    def matches(self, family: str) -> bool:
        return family.strip().lower() == self.family

    def has_builtin_default_api_base(self) -> bool:
        return self.endpoint_source == "builtin_default" and self.default_api_base is not None

    def uses_litellm_managed_endpoint(self) -> bool:
        return self.endpoint_source == "litellm_managed"


class DiscoveryStrategy(BaseModel):
    model_config = ConfigDict(frozen=True)

    protocol: DiscoveryProtocol
    models_path: str = "/v1/models"
    auth_scheme: DiscoveryAuthScheme = "none"
    paginated: bool = False
    default_api_base: str | None = None

    def normalized_models_path(self) -> str:
        value = self.models_path.strip() or "/v1/models"
        if value.startswith("/"):
            return value
        return f"/{value}"


_OPENAI_MODELS_STRATEGY = DiscoveryStrategy(
    protocol="openai_models",
    models_path="/v1/models",
    auth_scheme="bearer",
)
_ANTHROPIC_MODELS_STRATEGY = DiscoveryStrategy(
    protocol="anthropic_models",
    models_path="/v1/models",
    auth_scheme="anthropic",
    paginated=True,
)
_LITELLM_CATALOG_STRATEGY = DiscoveryStrategy(
    protocol="litellm_catalog",
)
_GEMINI_MODELS_STRATEGY = DiscoveryStrategy(
    protocol="gemini_models",
    models_path="/v1beta/models",
    auth_scheme="none",
    default_api_base="https://generativelanguage.googleapis.com",
)

_PROVIDER_RUNTIME_PROFILES: dict[str, ProviderRuntimeProfile] = {
    "openai": ProviderRuntimeProfile(
        family="openai",
        endpoint_source="builtin_default",
        default_api_base=_OPENAI_DEFAULT_API_BASE,
        auth_modes=["api_key", "oauth"],
    ),
    "anthropic": ProviderRuntimeProfile(
        family="anthropic",
        endpoint_source="builtin_default",
        default_api_base=_ANTHROPIC_DEFAULT_API_BASE,
        auth_modes=["api_key"],
    ),
    "deepseek": ProviderRuntimeProfile(
        family="deepseek",
        endpoint_source="builtin_default",
        default_api_base=_DEEPSEEK_DEFAULT_API_BASE,
        auth_modes=["api_key"],
    ),
    "groq": ProviderRuntimeProfile(
        family="groq",
        endpoint_source="builtin_default",
        default_api_base=_GROQ_DEFAULT_API_BASE,
        auth_modes=["api_key"],
    ),
    "xai": ProviderRuntimeProfile(
        family="xai",
        endpoint_source="builtin_default",
        default_api_base=_XAI_DEFAULT_API_BASE,
        auth_modes=["api_key"],
    ),
    "mistral": ProviderRuntimeProfile(
        family="mistral",
        endpoint_source="builtin_default",
        default_api_base=_MISTRAL_DEFAULT_API_BASE,
        auth_modes=["api_key"],
    ),
    "openrouter": ProviderRuntimeProfile(
        family="openai",
        endpoint_source="builtin_default",
        default_api_base=_OPENROUTER_DEFAULT_API_BASE,
        auth_modes=["api_key"],
    ),
    "siliconflow": ProviderRuntimeProfile(
        family="openai",
        endpoint_source="builtin_default",
        default_api_base=_SILICONFLOW_DEFAULT_API_BASE,
        auth_modes=["api_key"],
    ),
    "ollama": ProviderRuntimeProfile(
        family="ollama",
        endpoint_source="builtin_default",
        default_api_base=_OLLAMA_DEFAULT_API_BASE,
        auth_modes=["none"],
    ),
    "lm_studio": ProviderRuntimeProfile(
        family="lm_studio",
        endpoint_source="builtin_default",
        default_api_base=_LM_STUDIO_DEFAULT_API_BASE,
        auth_modes=["none"],
    ),
    "vllm": ProviderRuntimeProfile(
        family="vllm",
        endpoint_source="builtin_default",
        default_api_base=_VLLM_DEFAULT_API_BASE,
        auth_modes=["none"],
    ),
    "gemini": ProviderRuntimeProfile(
        family="gemini",
        endpoint_source="litellm_managed",
        auth_modes=["api_key"],
    ),
    "bedrock": ProviderRuntimeProfile(
        family="bedrock",
        endpoint_source="litellm_managed",
        auth_modes=["ambient"],
    ),
    "vertex_ai": ProviderRuntimeProfile(
        family="vertex_ai",
        endpoint_source="litellm_managed",
        auth_modes=["ambient"],
    ),
    "vertex_ai_beta": ProviderRuntimeProfile(
        family="vertex_ai_beta",
        endpoint_source="litellm_managed",
        auth_modes=["ambient"],
    ),
}

_FAMILY_DISCOVERY_STRATEGIES: dict[str, DiscoveryStrategy] = {
    "openai": _OPENAI_MODELS_STRATEGY,
    "openai_like": _OPENAI_MODELS_STRATEGY,
    "custom_openai": _OPENAI_MODELS_STRATEGY,
    "deepseek": _OPENAI_MODELS_STRATEGY,
    "groq": _OPENAI_MODELS_STRATEGY,
    "xai": _OPENAI_MODELS_STRATEGY,
    "mistral": _OPENAI_MODELS_STRATEGY,
    "openrouter": _OPENAI_MODELS_STRATEGY,
    "ollama": _OPENAI_MODELS_STRATEGY,
    "ollama_chat": _OPENAI_MODELS_STRATEGY,
    "lm_studio": _OPENAI_MODELS_STRATEGY,
    "vllm": _OPENAI_MODELS_STRATEGY,
    "hosted_vllm": _OPENAI_MODELS_STRATEGY,
    "anthropic": _ANTHROPIC_MODELS_STRATEGY,
    "gemini": _GEMINI_MODELS_STRATEGY,
    "bedrock": _LITELLM_CATALOG_STRATEGY,
    "vertex_ai": _LITELLM_CATALOG_STRATEGY,
    "vertex_ai_beta": _LITELLM_CATALOG_STRATEGY,
}

_SOURCE_BY_PROTOCOL: dict[DiscoveryProtocol, ProviderModelDiscoverySource] = {
    "openai_models": "models_api",
    "anthropic_models": "anthropic_models_api",
    "gemini_models": "models_api",
    "litellm_catalog": "litellm",
}


class ProviderModelDiscoveryRequest(BaseModel):
    provider_id: str
    family: str
    api_base: str | None = None
    api_key: str | None = Field(default=None, exclude=True)
    auth_style: Literal["x_api_key", "bearer"] | None = None


class ProviderModelDiscoveryResult(BaseModel):
    provider_id: str
    family: str
    source: ProviderModelDiscoverySource
    model_ids: tuple[str, ...] = ()
    endpoint: str | None = None


class ProviderModelDiscoveryService:
    @staticmethod
    def runtime_profile(
        provider_id: str,
        family: str,
    ) -> ProviderRuntimeProfile | None:
        provider_key = provider_id.strip().lower()
        profile = _PROVIDER_RUNTIME_PROFILES.get(provider_key)
        if profile is None:
            return None
        if not profile.matches(family):
            return None
        return profile

    @staticmethod
    def resolve_api_base(
        provider_id: str,
        family: str,
        api_base: str | None,
    ) -> str | None:
        normalized_api_base = (api_base or "").strip().rstrip("/")
        if normalized_api_base:
            return normalized_api_base

        profile = ProviderModelDiscoveryService.runtime_profile(provider_id, family)
        if profile is None or not profile.has_builtin_default_api_base():
            return None
        return profile.default_api_base

    @staticmethod
    def discovery_strategy(family: str) -> DiscoveryStrategy:
        return _FAMILY_DISCOVERY_STRATEGIES.get(
            family.strip().lower(),
            _LITELLM_CATALOG_STRATEGY,
        )

    @staticmethod
    def uses_litellm_managed_runtime_api_base(
        provider_id: str,
        family: str,
        api_base: str | None,
    ) -> bool:
        if (api_base or "").strip():
            return False
        profile = ProviderModelDiscoveryService.runtime_profile(provider_id, family)
        return profile.uses_litellm_managed_endpoint() if profile is not None else False

    @staticmethod
    def supported_auth_modes(
        provider_id: str,
        family: str,
    ) -> list[ProviderAuthMode]:
        profile = ProviderModelDiscoveryService.runtime_profile(provider_id, family)
        if profile is None:
            return []
        return list(profile.auth_modes)

    @staticmethod
    def supports_auth_mode(
        provider_id: str,
        family: str,
        auth_mode: ProviderAuthMode,
    ) -> bool:
        return auth_mode in ProviderModelDiscoveryService.supported_auth_modes(
            provider_id,
            family,
        )

    @staticmethod
    def credentials_managed_by_litellm(
        provider_id: str,
        family: str,
    ) -> bool:
        profile = ProviderModelDiscoveryService.runtime_profile(provider_id, family)
        if profile is None:
            return False
        return profile.credentials_managed_by_litellm

    @staticmethod
    def has_runtime_endpoint(
        provider_id: str,
        family: str,
        api_base: str | None,
    ) -> bool:
        return (
            ProviderModelDiscoveryService.resolve_api_base(provider_id, family, api_base) is not None
            or ProviderModelDiscoveryService.uses_litellm_managed_runtime_api_base(
                provider_id,
                family,
                api_base,
            )
        )

    @staticmethod
    def discover(
        request: ProviderModelDiscoveryRequest,
    ) -> ProviderModelDiscoveryResult:
        strategy = ProviderModelDiscoveryService.discovery_strategy(request.family)
        primary_result = ProviderModelDiscoveryService._discover_via_strategy(request, strategy)
        if primary_result is not None:
            return primary_result

        if strategy.protocol != "litellm_catalog":
            litellm_result = ProviderModelDiscoveryService._discover_via_litellm(request)
            if litellm_result is not None:
                return litellm_result

        return ProviderModelDiscoveryResult(
            provider_id=request.provider_id,
            family=request.family,
            source="none",
        )

    @staticmethod
    def fetch_model_ids(
        request: ProviderModelDiscoveryRequest,
    ) -> tuple[str, ...]:
        return ProviderModelDiscoveryService.discover(request).model_ids

    @staticmethod
    def _discover_via_strategy(
        request: ProviderModelDiscoveryRequest,
        strategy: DiscoveryStrategy,
    ) -> ProviderModelDiscoveryResult | None:
        if strategy.protocol == "litellm_catalog":
            return ProviderModelDiscoveryService._discover_via_litellm(request)
        return ProviderModelDiscoveryService._discover_via_http_models_api(request, strategy)

    @staticmethod
    def _discover_via_http_models_api(
        request: ProviderModelDiscoveryRequest,
        strategy: DiscoveryStrategy,
    ) -> ProviderModelDiscoveryResult | None:
        endpoint = ProviderModelDiscoveryService._strategy_models_endpoint(
            request,
            strategy,
        )
        if endpoint is None:
            return None
        if request.api_key is None and request.api_base is None:
            return None

        headers = ProviderModelDiscoveryService._build_headers(strategy, request.api_key, request.auth_style)

        try:
            with httpx.Client(timeout=15.0) as client:
                if strategy.paginated:
                    model_ids = ProviderModelDiscoveryService._collect_paginated_model_ids(
                        client,
                        endpoint=ProviderModelDiscoveryService._append_auth_query(
                            endpoint,
                            strategy,
                            request.api_key,
                        ),
                        headers=headers,
                        cursor_param_name="after_id",
                    )
                else:
                    response = client.get(
                        ProviderModelDiscoveryService._append_auth_query(
                            endpoint,
                            strategy,
                            request.api_key,
                        ),
                        headers=headers,
                    )
                    response.raise_for_status()
                    model_ids = ProviderModelDiscoveryService._parse_model_ids(response.json())
        except httpx.HTTPStatusError as exc:
            logger.warning(
                "failed to discover models via http models api for provider={} family={} protocol={} status={} body={}",
                request.provider_id,
                request.family,
                strategy.protocol,
                exc.response.status_code,
                ProviderModelDiscoveryService._response_preview(exc.response),
            )
            if exc.response.status_code in {400, 401, 403}:
                return ProviderModelDiscoveryResult(
                    provider_id=request.provider_id,
                    family=request.family,
                    source="none",
                    endpoint=endpoint,
                )
            return None
        except Exception as exc:
            logger.warning(
                "failed to discover models via http models api for provider={} family={} protocol={}: {}: {}",
                request.provider_id,
                request.family,
                strategy.protocol,
                type(exc).__name__,
                exc,
            )
            return None

        return ProviderModelDiscoveryResult(
            provider_id=request.provider_id,
            family=request.family,
            source=_SOURCE_BY_PROTOCOL[strategy.protocol],
            model_ids=model_ids,
            endpoint=endpoint,
        )

    @staticmethod
    def _discover_via_litellm(
        request: ProviderModelDiscoveryRequest,
    ) -> ProviderModelDiscoveryResult | None:
        if (
            not request.api_key
            and not request.api_base
            and not ProviderModelDiscoveryService.credentials_managed_by_litellm(
                request.provider_id,
                request.family,
            )
        ):
            return None

        try:
            model_ids = tuple(
                ProviderModelDiscoveryService._ordered_model_ids(
                    get_valid_models(
                        check_provider_endpoint=True,
                        custom_llm_provider=request.family,
                        api_key=request.api_key,
                        api_base=request.api_base,
                    )
                )
            )
        except Exception as exc:
            logger.warning(
                "failed to discover models via litellm for provider={} family={}: {}: {}",
                request.provider_id,
                request.family,
                type(exc).__name__,
                exc,
            )
            return None

        return ProviderModelDiscoveryResult(
            provider_id=request.provider_id,
            family=request.family,
            source="litellm",
            model_ids=model_ids,
        )

    @staticmethod
    def _collect_paginated_model_ids(
        client: httpx.Client,
        *,
        endpoint: str,
        headers: dict[str, str],
        cursor_param_name: str,
    ) -> tuple[str, ...]:
        ordered: list[str] = []
        seen: set[str] = set()
        cursor: str | None = None

        while True:
            params = {cursor_param_name: cursor} if cursor else None
            response = client.get(endpoint, headers=headers, params=params)
            response.raise_for_status()
            payload = response.json()

            batch = ProviderModelDiscoveryService._parse_model_ids(payload)
            for model_id in batch:
                if model_id in seen:
                    continue
                seen.add(model_id)
                ordered.append(model_id)

            if not ProviderModelDiscoveryService._has_more(payload):
                break

            cursor = ProviderModelDiscoveryService._next_cursor(payload, batch)
            if not cursor:
                break

        return tuple(ordered)

    @staticmethod
    def _parse_model_ids(payload: object) -> tuple[str, ...]:
        data = payload if isinstance(payload, list) else []
        if isinstance(payload, Mapping):
            payload_mapping = cast(Mapping[str, object], payload)
            raw_data = payload_mapping.get("data")
            if isinstance(raw_data, list):
                data = raw_data
            raw_models = payload_mapping.get("models")
            if isinstance(raw_models, list):
                data = raw_models

        ordered: list[str] = []
        seen: set[str] = set()
        for item in data:
            if not isinstance(item, Mapping):
                continue
            item_mapping = cast(Mapping[str, object], item)
            model_id = str(item_mapping.get("id") or item_mapping.get("name") or "").strip()
            if model_id.startswith("models/"):
                model_id = model_id[len("models/"):]
            if not model_id or model_id in seen:
                continue
            seen.add(model_id)
            ordered.append(model_id)
        return tuple(ordered)

    @staticmethod
    def _has_more(payload: object) -> bool:
        if not isinstance(payload, Mapping):
            return False
        payload_mapping = cast(Mapping[str, object], payload)
        return payload_mapping.get("has_more") is True

    @staticmethod
    def _next_cursor(payload: object, batch: tuple[str, ...]) -> str | None:
        if not isinstance(payload, Mapping):
            return None
        payload_mapping = cast(Mapping[str, object], payload)
        last_id = str(payload_mapping.get("last_id") or "").strip()
        if last_id:
            return last_id
        if batch:
            return batch[-1]
        return None

    @staticmethod
    def _strategy_models_endpoint(
        request: ProviderModelDiscoveryRequest,
        strategy: DiscoveryStrategy,
    ) -> str | None:
        if request.api_base:
            return ProviderModelDiscoveryService._models_endpoint(
                request.api_base,
                path=strategy.normalized_models_path(),
            )
        api_base = ProviderModelDiscoveryService.resolve_api_base(
            request.provider_id,
            request.family,
            None,
        )
        if api_base is None:
            api_base = strategy.default_api_base
        if api_base is None:
            return None
        return ProviderModelDiscoveryService._models_endpoint(
            api_base,
            path=strategy.normalized_models_path(),
        )

    @staticmethod
    def _models_endpoint(
        api_base: str | None,
        *,
        path: str,
    ) -> str | None:
        normalized_base = (api_base or "").strip().rstrip("/")
        if not normalized_base:
            return None
        normalized_path = path.strip() or "/v1/models"
        if not normalized_path.startswith("/"):
            normalized_path = f"/{normalized_path}"
        if normalized_base.endswith("/models") or normalized_base.endswith(normalized_path):
            return normalized_base
        if normalized_path.startswith("/v1/") and normalized_base.endswith("/v1"):
            return f"{normalized_base}{normalized_path[3:]}"
        return f"{normalized_base}{normalized_path}"

    @staticmethod
    def _build_headers(
        strategy: DiscoveryStrategy,
        api_key: str | None,
        auth_style: Literal["x_api_key", "bearer"] | None = None,
    ) -> dict[str, str]:
        if strategy.auth_scheme == "anthropic":
            if auth_style == "bearer":
                headers = {"accept": "application/json"}
                if api_key:
                    headers["authorization"] = f"Bearer {api_key}"
                return headers
            headers = {
                "anthropic-version": _ANTHROPIC_VERSION,
            }
            if api_key:
                headers["x-api-key"] = api_key
            return headers

        headers = {"accept": "application/json"}
        if strategy.auth_scheme == "bearer" and api_key:
            headers["authorization"] = f"Bearer {api_key}"
        return headers

    @staticmethod
    def _append_auth_query(
        endpoint: str,
        strategy: DiscoveryStrategy,
        api_key: str | None,
    ) -> str:
        if strategy.protocol != "gemini_models" or not api_key:
            return endpoint
        separator = "&" if "?" in endpoint else "?"
        return f"{endpoint}{separator}key={api_key}"

    @staticmethod
    def _response_preview(response: httpx.Response) -> str:
        body = response.text.strip()
        if not body:
            return "<empty>"
        if len(body) > 500:
            return f"{body[:500]}..."
        return body

    @staticmethod
    def _ordered_model_ids(raw_model_ids: object) -> tuple[str, ...]:
        ordered: list[str] = []
        seen: set[str] = set()
        if not isinstance(raw_model_ids, list):
            return ()
        for raw_model_id in raw_model_ids:
            model_id = str(raw_model_id).strip()
            if not model_id or model_id in seen:
                continue
            seen.add(model_id)
            ordered.append(model_id)
        return tuple(ordered)

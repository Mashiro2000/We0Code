from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Callable, Literal

from litellm import LITELLM_CHAT_PROVIDERS
from prompt_toolkit.formatted_text import FormattedText

from we0_agent.common.domain.entities.model_card import (
    ModelCard,
    ModelFeature,
    ModelKind,
    ModelRequestOptions,
)
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.provider.provider_config_service import (
    ProviderConfigService,
)
from we0_agent.tui.layout import InputFrameRenderer
from we0_agent.tui.panel_search import (
    SEARCH_BOX_LINE_COUNT,
    PanelSearchRenderer,
    PanelSearchState,
)
from we0_agent.tui.theme_tokens import style as themed_style
from we0_agent.tui.prompt_local_panel import (
    PromptLocalPanelFormatter,
    PromptLocalInputFrameRenderer,
    PromptLocalPanelLine,
    PromptLocalPanelSpec,
)
from we0_agent.tui.viewport_lines import FixedWindowViewport

ProviderView = Literal[
    "list",
    "detail",
    "provider_edit",
    "provider_edit_family",
    "models",
    "model_detail",
    "model_features",
    "custom_provider",
    "custom_provider_family",
    "custom_model",
]
ProviderListEntryKind = Literal["provider", "custom_provider", "custom_provider_draft"]
ProviderModelListEntryKind = Literal["model", "custom_model"]
ProviderPanelTextInputScope = Literal["provider_edit", "custom_provider", "custom_model"]
ProviderPanelTextInputField = Literal["provider_id", "api_base", "api_key", "model_id"]

CUSTOM_PROVIDER_ROW_KEY = "__custom_provider__"
CUSTOM_MODEL_ROW_KEY = "__custom_model__"
CUSTOM_PROVIDER_FAMILIES: tuple[str, ...] = tuple(
    sorted(
        {
            str(provider).strip()
            for provider in LITELLM_CHAT_PROVIDERS
            if str(provider).strip()
        }
    )
)
DEFAULT_CUSTOM_PROVIDER_FAMILY = (
    "openai"
    if "openai" in CUSTOM_PROVIDER_FAMILIES
    else (CUSTOM_PROVIDER_FAMILIES[0] if CUSTOM_PROVIDER_FAMILIES else "openai")
)
CUSTOM_PROVIDER_FIELDS: tuple[str, ...] = (
    "provider_id",
    "family",
    "api_base",
    "api_key",
    "enabled",
)
CUSTOM_MODEL_FIELDS: tuple[str, ...] = (
    "model_id",
    "enabled",
    "features",
    "mode",
)
PROVIDER_EDIT_FIELDS: tuple[str, ...] = (
    "family",
    "api_base",
    "api_key",
    "auth_style",
    "enabled",
)
MODEL_FEATURE_CHOICES: tuple[ModelFeature, ...] = ("defer_loading",)
MODEL_KIND_CHOICES: tuple[ModelKind, ...] = (
    "completion",
    "embedding",
    "image_generation",
    "chat",
    "audio_transcription",
    "audio_speech",
    "responses",
)


@dataclass(slots=True)
class ProviderPanelController:
    _open: bool = False

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False

    @property
    def is_open(self) -> bool:
        return self._open


@dataclass(slots=True, frozen=True)
class ProviderPanelModelItem:
    model_id: str
    enabled: bool = True
    features: tuple[ModelFeature, ...] | None = None
    model_options: ModelRequestOptions = field(default_factory=ModelRequestOptions)
    mode: ModelKind | None = None
    max_tokens: int | None = None
    context_window: int | None = None
    draft_key: str | None = None


@dataclass(slots=True, frozen=True)
class ProviderPanelItem:
    key: str
    provider_id: str
    enabled: bool
    source_scope: str
    family: str
    api_base: str | None
    models: tuple[ProviderPanelModelItem, ...]
    resolved_api_base: str | None = None
    api_key: str | None = None
    auth_style: Literal["x_api_key", "bearer"] | None = None

    @property
    def model_ids(self) -> tuple[str, ...]:
        return tuple(model.model_id for model in self.models)


@dataclass(slots=True, frozen=True)
class ProviderPanelSnapshot:
    items: tuple[ProviderPanelItem, ...] = ()
    error: str | None = None

    @property
    def total_count(self) -> int:
        return len(self.items)


@dataclass(slots=True, frozen=True)
class ProviderPanelSaveRestoreState:
    view: ProviderView
    selected_key: str | None
    provider_id: str | None
    model_id: str | None
    detail_action: str | None
    model_detail_action: str | None
    feature_choice: ModelFeature | None
    family_choice: str | None
    selected_custom_provider_id: str | None
    provider_edit_field_index: int
    custom_field_index: int
    custom_model_field_index: int


@dataclass(slots=True, frozen=True)
class ProviderPanelTextInput:
    scope: ProviderPanelTextInputScope
    field_name: ProviderPanelTextInputField
    value: str


AUTH_STYLE_CHOICES: tuple[str, ...] = ("x_api_key", "bearer")

@dataclass(slots=True)
class ProviderConnectionDraft:
    family: str = DEFAULT_CUSTOM_PROVIDER_FAMILY
    api_base: str = ""
    api_key: str = ""
    auth_style: str = "x_api_key"


@dataclass(slots=True)
class ProviderPanelDraft:
    enabled: bool | None = None
    model_ids: tuple[str, ...] | None = None
    provider_connection: ProviderConnectionDraft | None = None
    model_enabled_overrides: dict[str, bool] = field(default_factory=dict)
    model_feature_overrides: dict[str, tuple[ModelFeature, ...]] = field(default_factory=dict)
    model_mode_overrides: dict[str, ModelKind] = field(default_factory=dict)
    deleted: bool = False

    @property
    def has_changes(self) -> bool:
        return (
            self.enabled is not None
            or self.model_ids is not None
            or self.provider_connection is not None
            or bool(self.model_enabled_overrides)
            or bool(self.model_feature_overrides)
            or bool(self.model_mode_overrides)
            or self.deleted
        )


@dataclass(slots=True, frozen=True)
class ProviderListEntry:
    key: str
    kind: ProviderListEntryKind
    provider_id: str
    family: str | None = None
    enabled: bool = False
    source_scope: str = "user"
    model_count: int = 0
    enabled_model_count: int = 0
    status: str = ""
    api_base: str | None = None


@dataclass(slots=True, frozen=True)
class ProviderModelListEntry:
    key: str
    kind: ProviderModelListEntryKind
    model: ProviderPanelModelItem | None = None


@dataclass(slots=True)
class CustomProviderDraft:
    key: str
    provider_id: str = ""
    family: str = DEFAULT_CUSTOM_PROVIDER_FAMILY
    api_base: str = ""
    api_key: str = ""
    enabled: bool = False

    @property
    def has_values(self) -> bool:
        return any(
            (
                self.provider_id.strip(),
                self.api_base.strip(),
                self.api_key.strip(),
            )
        ) or self.family != DEFAULT_CUSTOM_PROVIDER_FAMILY or self.enabled


@dataclass(slots=True)
class CustomModelDraft:
    key: str
    provider_id: str
    model_id: str = ""
    enabled: bool = False
    features: tuple[ModelFeature, ...] | None = None
    mode: ModelKind | None = None

    @property
    def has_values(self) -> bool:
        return bool(self.model_id.strip()) or self.enabled or bool(self.features) or self.mode is not None


def _model_status_text(enabled: bool) -> str:
    return "active" if enabled else "inactive"


def _model_active_value(enabled: bool) -> str:
    return "true" if enabled else "false"


class ProviderPanelActions:
    @staticmethod
    async def _run(
        message_fn: Callable[[], str],
        *,
        reload_runtime: bool = True,
    ) -> str:
        message = await asyncio.to_thread(message_fn)
        if reload_runtime:
            model_card_manager.reload_from_shared_config()
        return message

    @staticmethod
    async def set_enabled(
        provider_id: str,
        enabled: bool,
        *,
        reload_runtime: bool = True,
    ) -> str:
        return await ProviderPanelActions._run(
            lambda: ProviderConfigService.set_enabled(
                provider_id,
                enabled,
                scope="user",
            ).message,
            reload_runtime=reload_runtime,
        )

    @staticmethod
    async def fetch(
        provider_id: str,
        *,
        reload_runtime: bool = True,
    ) -> str:
        return await ProviderPanelActions._run(
            lambda: ProviderConfigService.fetch_models(
                provider_id,
                scope="user",
            ).message,
            reload_runtime=reload_runtime,
        )

    @staticmethod
    async def fetch_model_ids(provider_id: str) -> tuple[str, ...]:
        return await asyncio.to_thread(
            lambda: ProviderConfigService.fetch_model_ids(
                provider_id,
                scope="user",
            )
        )

    @staticmethod
    async def clear(
        provider_id: str,
        *,
        reload_runtime: bool = True,
    ) -> str:
        return await ProviderPanelActions._run(
            lambda: ProviderConfigService.clear_models(
                provider_id,
                scope="user",
            ).message,
            reload_runtime=reload_runtime,
        )

    @staticmethod
    async def replace_models(
        provider_id: str,
        model_ids: tuple[str, ...],
        *,
        reload_runtime: bool = True,
    ) -> str:
        return await ProviderPanelActions._run(
            lambda: ProviderConfigService.replace_models(
                provider_id,
                list(model_ids),
                scope="user",
            ).message,
            reload_runtime=reload_runtime,
        )

    @staticmethod
    async def set_model_enabled(
        provider_id: str,
        model_id: str,
        enabled: bool,
        *,
        reload_runtime: bool = True,
    ) -> str:
        return await ProviderPanelActions._run(
            lambda: ProviderConfigService.set_model_enabled(
                provider_id,
                model_id,
                enabled,
                scope="user",
            ).message,
            reload_runtime=reload_runtime,
        )

    @staticmethod
    async def set_model_features(
        provider_id: str,
        model_id: str,
        features: tuple[ModelFeature, ...],
        *,
        reload_runtime: bool = True,
    ) -> str:
        return await ProviderPanelActions._run(
            lambda: ProviderConfigService.set_model_features(
                provider_id,
                model_id,
                list(features),
                scope="user",
            ).message,
            reload_runtime=reload_runtime,
        )

    @staticmethod
    async def set_model_mode(
        provider_id: str,
        model_id: str,
        mode: ModelKind,
        *,
        reload_runtime: bool = True,
    ) -> str:
        return await ProviderPanelActions._run(
            lambda: ProviderConfigService.set_model_mode(
                provider_id,
                model_id,
                mode,
                scope="user",
            ).message,
            reload_runtime=reload_runtime,
        )

    @staticmethod
    async def set_provider_field(
        provider_id: str,
        field_name: str,
        value: str,
        *,
        reload_runtime: bool = True,
    ) -> str:
        return await ProviderPanelActions._run(
            lambda: ProviderConfigService.set_provider_field(
                provider_id,
                field_name,
                value,
                scope="user",
            ).message,
            reload_runtime=reload_runtime,
        )

    @staticmethod
    async def delete_provider(
        provider_id: str,
        *,
        reload_runtime: bool = True,
    ) -> str:
        return await ProviderPanelActions._run(
            lambda: ProviderConfigService.delete_provider(
                provider_id,
                scope="user",
            ).message,
            reload_runtime=reload_runtime,
        )

    @staticmethod
    async def create_provider(
        draft: CustomProviderDraft,
        *,
        reload_runtime: bool = True,
    ) -> str:
        def _create() -> str:
            provider_id = draft.provider_id.strip()
            ProviderConfigService.create_provider(
                provider_id,
                api_format=draft.family,
                api_base=draft.api_base.strip() or None,
                scope="user",
            )
            if draft.api_key.strip():
                ProviderConfigService.set_provider_field(
                    provider_id,
                    "api_key",
                    draft.api_key,
                    scope="user",
                )
            if not draft.enabled:
                ProviderConfigService.set_enabled(
                    provider_id,
                    False,
                    scope="user",
                )
            return f'Created provider "{provider_id}" in user config'

        return await ProviderPanelActions._run(
            _create,
            reload_runtime=reload_runtime,
        )


class ProviderPanel:
    def __init__(
        self,
        controller: ProviderPanelController,
        *,
        notify: Callable[[str], None],
        input_frame: InputFrameRenderer | None = None,
        request_refresh: Callable[[], None] | None = None,
    ) -> None:
        self._controller = controller
        self._notify = notify
        self._input_frame = input_frame or PromptLocalInputFrameRenderer()
        self._request_refresh = request_refresh or (lambda: None)
        self._snapshot = ProviderPanelSnapshot()
        self._drafts: dict[str, ProviderPanelDraft] = {}
        self._custom_provider_drafts: dict[str, CustomProviderDraft] = {}
        self._custom_model_drafts: dict[str, CustomModelDraft] = {}
        self._provider_search = PanelSearchState()
        self._model_search = PanelSearchState()
        self._feature_search = PanelSearchState()
        self._family_search = PanelSearchState()
        self._selected_key: str | None = None
        self._editing_custom_provider_key: str | None = None
        self._editing_custom_model_key: str | None = None
        self._view: ProviderView = "list"
        self._selected_action_index = 0
        self._selected_model_index = 0
        self._model_window_start = 0
        self._selected_model_detail_action_index = 0
        self._selected_feature_index = 0
        self._selected_provider_edit_field_index = 0
        self._selected_custom_field_index = 0
        self._selected_custom_model_field_index = 0
        self._selected_family_index = 0
        self._custom_provider_counter = 0
        self._custom_model_counter = 0
        self._api_key_visibility_override: bool | None = None
        self._text_cursor_pos: int | None = None
        self._render_cache_key: tuple[object, ...] | None = None
        self._render_cache_value = FormattedText([])
        self._render_cache_line_count = 0

    @property
    def is_open(self) -> bool:
        return self._controller.is_open

    @property
    def view(self) -> ProviderView:
        return self._view

    @property
    def in_detail(self) -> bool:
        return self._view != "list"

    @property
    def is_custom_provider_open(self) -> bool:
        return self._view == "custom_provider"

    @property
    def is_custom_provider_family_open(self) -> bool:
        return self._view == "custom_provider_family"

    @property
    def is_custom_model_open(self) -> bool:
        return self._view == "custom_model"

    def restore_view(self, view: ProviderView) -> None:
        if self._selected_key is not None:
            self._view = view

    @property
    def is_provider_edit_open(self) -> bool:
        return self._view == "provider_edit"

    @property
    def is_model_features_open(self) -> bool:
        return self._view == "model_features"

    @property
    def has_changes(self) -> bool:
        return (
            any(draft.has_changes for draft in self._drafts.values())
            or bool(self._custom_provider_drafts)
            or bool(self._custom_model_drafts)
        )

    @property
    def is_searchable(self) -> bool:
        return self._view in {
            "list",
            "models",
            "model_features",
            "custom_provider_family",
            "provider_edit_family",
        }

    @property
    def is_search_active(self) -> bool:
        return self._current_search_state().active if self.is_searchable else False

    @property
    def search_query(self) -> str:
        return self._current_search_state().query if self.is_searchable else ""

    def open(self) -> None:
        self._controller.open()
        self._drafts = {}
        self._custom_provider_drafts = {}
        self._custom_model_drafts = {}
        self._provider_search.reset()
        self._model_search.reset()
        self._feature_search.reset()
        self._family_search.reset()
        self._selected_key = None
        self._editing_custom_provider_key = None
        self._editing_custom_model_key = None
        self._hide_api_key_reveal()
        self._view = "list"
        self._selected_action_index = 0
        self._selected_model_index = 0
        self._model_window_start = 0
        self._selected_model_detail_action_index = 0
        self._selected_feature_index = 0
        self._selected_provider_edit_field_index = 0
        self._selected_custom_field_index = 0
        self._selected_custom_model_field_index = 0
        self._selected_family_index = 0
        self._ensure_selection()

    def close(self) -> None:
        self._controller.close()
        self._drafts = {}
        self._custom_provider_drafts = {}
        self._custom_model_drafts = {}
        self._provider_search.reset()
        self._model_search.reset()
        self._feature_search.reset()
        self._family_search.reset()
        self._selected_key = None
        self._editing_custom_provider_key = None
        self._editing_custom_model_key = None
        self._hide_api_key_reveal()
        self._view = "list"
        self._selected_action_index = 0
        self._selected_model_index = 0
        self._model_window_start = 0
        self._selected_model_detail_action_index = 0
        self._selected_feature_index = 0
        self._selected_provider_edit_field_index = 0
        self._selected_custom_field_index = 0
        self._selected_custom_model_field_index = 0
        self._selected_family_index = 0

    async def refresh(self) -> bool:
        previous_snapshot = self._snapshot
        self._snapshot = await build_provider_snapshot()
        keys = {item.key for item in self._snapshot.items}
        self._drafts = {
            key: draft for key, draft in self._drafts.items()
            if key in keys and draft.has_changes
        }
        self._ensure_selection()
        return self._snapshot != previous_snapshot

    def move(self, delta: int) -> None:
        if self._view == "list":
            entries = self._visible_list_entries()
            if not entries:
                return
            current_index = self._selected_list_index(entries)
            self._selected_key = entries[max(0, min(len(entries) - 1, current_index + delta))].key
            return
        if self._view == "detail":
            actions = self._detail_actions()
            if not actions:
                return
            self._selected_action_index = max(0, min(len(actions) - 1, self._selected_action_index + delta))
            return
        if self._view == "provider_edit":
            item = self.current_item()
            visible = self._provider_edit_visible_fields(item) if item is not None else PROVIDER_EDIT_FIELDS
            self._selected_provider_edit_field_index = max(
                0,
                min(len(visible) - 1, self._selected_provider_edit_field_index + delta),
            )
            self._text_cursor_pos = None
            self._hide_api_key_reveal()
            return
        if self._view == "custom_provider":
            self._selected_custom_field_index = max(
                0,
                min(len(CUSTOM_PROVIDER_FIELDS) - 1, self._selected_custom_field_index + delta),
            )
            self._text_cursor_pos = None
            self._hide_api_key_reveal()
            return
        if self._view == "custom_model":
            self._selected_custom_model_field_index = max(
                0,
                min(len(CUSTOM_MODEL_FIELDS) - 1, self._selected_custom_model_field_index + delta),
            )
            self._text_cursor_pos = None
            self._hide_api_key_reveal()
            return
        if self._view in {"custom_provider_family", "provider_edit_family"}:
            families = self._visible_family_options()
            if not families:
                self._selected_family_index = 0
                return
            self._selected_family_index = max(
                0,
                min(len(families) - 1, self._selected_family_index + delta),
            )
            return
        if self._view == "model_detail":
            actions = self._model_detail_actions()
            if not actions:
                return
            self._selected_model_detail_action_index = max(
                0,
                min(len(actions) - 1, self._selected_model_detail_action_index + delta),
            )
            return
        if self._view == "model_features":
            features = self._visible_feature_choices()
            if not features:
                self._selected_feature_index = 0
                return
            self._selected_feature_index = max(
                0,
                min(len(features) - 1, self._selected_feature_index + delta),
            )
            return

        item = self.current_item()
        entries = self._visible_model_entries(item) if item is not None else ()
        if not entries:
            return
        self._selected_model_index = max(0, min(len(entries) - 1, self._selected_model_index + delta))
        self._model_window_start = FixedWindowViewport.next_start(
            total_items=len(entries),
            focus_index=self._selected_model_index,
            current_start=self._model_window_start,
            max_visible=10,
        )

    def open_detail(self) -> None:
        self._hide_api_key_reveal()
        entry = self.current_list_entry()
        if entry is None:
            self._notify("No providers configured")
            return
        if entry.kind == "provider":
            self._view = "detail"
            self._provider_search.deactivate()
            self._selected_action_index = 0
            return
        if entry.kind == "custom_provider":
            self._start_custom_provider()
            return
        self._edit_custom_provider(entry.key)

    async def activate_selected(self) -> None:
        if self._view == "list":
            self.open_detail()
            return

        if self._view == "custom_provider":
            self._activate_custom_provider_field()
            return

        if self._view == "custom_model":
            self._activate_custom_model_field()
            return

        if self._view == "custom_provider_family":
            self._confirm_custom_provider_family()
            return

        if self._view == "provider_edit_family":
            self._confirm_provider_edit_family()
            return

        item = self.current_item()
        if item is None:
            self._notify("No providers configured")
            return

        if self._view == "models":
            entry = self.current_model_entry()
            if entry is None:
                return
            if entry.kind == "custom_model":
                if entry.model is None:
                    self._start_custom_model(item)
                    return
                self._edit_custom_model(entry.model)
                return
            self._view = "model_detail"
            return

        if self._view == "model_detail":
            model = self.current_model()
            if model is None:
                return
            actions = self._model_detail_actions()
            if not actions:
                return
            action = actions[self._selected_model_detail_action_index][0]
            if action == "toggle_enabled":
                self._toggle_model_enabled(item, model)
                return
            if action == "features":
                self._feature_search.reset()
                self._selected_feature_index = 0
                self._view = "model_features"
                self._ensure_selection()
                return
            if action == "cycle_mode":
                self._cycle_model_mode(item, model)
            return

        if self._view == "model_features":
            self._toggle_selected_model_feature(item)
            return

        if self._view == "provider_edit":
            self._activate_provider_edit_field(item)
            return

        actions = self._detail_actions()
        if not actions:
            return
        action = actions[self._selected_action_index][0]
        if action == "edit":
            self._start_provider_edit(item)
            return
        if action == "models":
            self._view = "models"
            self._model_search.reset()
            self._selected_model_index = 0
            self._model_window_start = 0
            return
        if action == "fetch":
            await self._fetch_models(item)
            return
        if action == "clear":
            self._clear_models(item)
            return
        if action == "toggle_enabled":
            self._toggle_enabled(item)
            return
        if action == "delete":
            await self._delete_provider(item)
            return

    async def save(self) -> str:
        if not self.has_changes:
            return "No changes"

        restore_state = self._capture_save_restore_state()

        try:
            self._validate_custom_provider_drafts()
            self._validate_custom_model_drafts()
        except ValueError as exc:
            self._notify(str(exc))
            return str(exc)

        messages: list[str] = []
        for item in self._snapshot.items:
            draft = self._drafts.get(item.provider_id)
            custom_model_drafts = self._custom_model_drafts_for_provider(item.provider_id)
            if (draft is None or not draft.has_changes) and not custom_model_drafts:
                continue

            if draft is not None and draft.deleted:
                messages.append(
                    await ProviderPanelActions.delete_provider(
                        item.provider_id,
                        reload_runtime=False,
                    )
                )
                continue

            if draft is not None and draft.provider_connection is not None:
                original_family = item.family.strip()
                current_family = draft.provider_connection.family.strip()
                if current_family and current_family != original_family:
                    messages.append(
                        await ProviderPanelActions.set_provider_field(
                            item.provider_id,
                            "api_format",
                            draft.provider_connection.family,
                            reload_runtime=False,
                        )
                    )

                original_api_base = (item.api_base or "").strip()
                current_api_base = draft.provider_connection.api_base.strip()
                if current_api_base != original_api_base:
                    messages.append(
                        await ProviderPanelActions.set_provider_field(
                            item.provider_id,
                            "api_base",
                            draft.provider_connection.api_base,
                            reload_runtime=False,
                        )
                    )

                original_api_key = (item.api_key or "").strip()
                current_api_key = draft.provider_connection.api_key.strip()
                if current_api_key != original_api_key:
                    messages.append(
                        await ProviderPanelActions.set_provider_field(
                            item.provider_id,
                            "api_key",
                            draft.provider_connection.api_key,
                            reload_runtime=False,
                        )
                    )

                original_auth_style = (item.auth_style or "x_api_key").strip()
                current_auth_style = draft.provider_connection.auth_style.strip()
                if current_auth_style != original_auth_style:
                    messages.append(
                        await ProviderPanelActions.set_provider_field(
                            item.provider_id,
                            "auth_style",
                            current_auth_style,
                            reload_runtime=False,
                        )
                    )

            if draft is not None and draft.enabled is not None and draft.enabled != item.enabled:
                messages.append(
                    await ProviderPanelActions.set_enabled(
                        item.provider_id,
                        draft.enabled,
                        reload_runtime=False,
                    )
                )

            effective_model_ids = self._effective_model_ids(item)
            if ((draft is not None and draft.model_ids is not None) or custom_model_drafts) and effective_model_ids != item.model_ids:
                if effective_model_ids:
                    messages.append(
                        await ProviderPanelActions.replace_models(
                            item.provider_id,
                            effective_model_ids,
                            reload_runtime=False,
                        )
                    )
                else:
                    messages.append(
                        await ProviderPanelActions.clear(
                            item.provider_id,
                            reload_runtime=False,
                        )
                    )

            for model in self._effective_models(item):
                original_enabled = self._original_model_enabled(item, model.model_id)
                if model.enabled == original_enabled:
                    pass
                else:
                    messages.append(
                        await ProviderPanelActions.set_model_enabled(
                            item.provider_id,
                            model.model_id,
                            model.enabled,
                            reload_runtime=False,
                        )
                    )
                original_features = tuple(self._original_model_features(item, model.model_id) or ())
                current_features = tuple(model.features or ())
                if current_features != original_features:
                    messages.append(
                        await ProviderPanelActions.set_model_features(
                            item.provider_id,
                            model.model_id,
                            current_features,
                            reload_runtime=False,
                        )
                    )
                original_mode = self._original_model_mode(item, model.model_id)
                current_mode = model.mode
                if current_mode != original_mode and current_mode is not None:
                    messages.append(
                        await ProviderPanelActions.set_model_mode(
                            item.provider_id,
                            model.model_id,
                            current_mode,
                            reload_runtime=False,
                        )
                    )

        for draft in self._custom_provider_drafts.values():
            if not draft.provider_id.strip():
                continue
            messages.append(
                await ProviderPanelActions.create_provider(
                    draft,
                    reload_runtime=False,
                )
            )

        model_card_manager.reload_from_shared_config()
        await self.refresh()
        self._drafts = {}
        self._custom_provider_drafts = {}
        self._custom_model_drafts = {}
        self._editing_custom_provider_key = None
        self._editing_custom_model_key = None
        self._restore_save_restore_state(restore_state)
        self._request_repaint()

        if not messages:
            return "No changes"
        if len(messages) == 1:
            return messages[0]
        return f"Saved provider changes ({len(messages)} operations)"

    def go_back(self) -> None:
        self._hide_api_key_reveal()
        if self._view == "model_features":
            self._feature_search.reset()
            self._view = "custom_model" if self._editing_custom_model_key is not None else "model_detail"
            return
        if self._view == "provider_edit":
            item = self.current_item()
            if item is not None:
                self._prune_provider_connection(item)
                self._prune_draft(item.provider_id)
            self._selected_provider_edit_field_index = 0
            self._view = "detail"
            return
        if self._view == "provider_edit_family":
            self._family_search.reset()
            self._view = "provider_edit"
            return
        if self._view == "model_detail":
            self._view = "models"
            return
        if self._view == "models":
            self._model_search.reset()
            self._view = "detail"
            return
        if self._view == "detail":
            self._view = "list"
            return
        if self._view == "custom_provider":
            self._finish_custom_provider_edit()
            return
        if self._view == "custom_model":
            self._finish_custom_model_edit()
            return
        if self._view == "custom_provider_family":
            self._family_search.reset()
            self._view = "custom_provider"
            return
        self.close()

    def start_search(self) -> None:
        if not self.is_searchable:
            return
        self._current_search_state().activate()
        self._ensure_selection()

    def accept_search_selection(self) -> None:
        if not self.is_searchable:
            return
        self._current_search_state().deactivate()
        self._ensure_selection()

    def clear_search(self) -> bool:
        if not self.is_searchable:
            return False
        search = self._current_search_state()
        if search.has_query:
            search.clear()
            self._ensure_selection()
            return True
        if search.active:
            search.deactivate()
            return True
        return False

    def search_input(self, char: str) -> None:
        if not self.is_searchable:
            return
        search = self._current_search_state()
        search.activate()
        search.input(char)
        self._ensure_selection()

    def search_backspace(self) -> None:
        if not self.is_searchable:
            return
        search = self._current_search_state()
        if search.query:
            search.backspace()
            self._ensure_selection()
            return
        search.deactivate()

    def set_search_query(self, query: str) -> None:
        if not self.is_searchable:
            return
        self._current_search_state().query = query
        self._ensure_selection()

    def resume_search_backspace(self) -> bool:
        if not self.is_searchable:
            return False
        search = self._current_search_state()
        if search.active or not search.has_query:
            return False
        search.activate()
        search.backspace()
        self._ensure_selection()
        return True

    def custom_provider_input(self, char: str) -> None:
        text_input = self.current_text_input()
        if text_input is None or text_input.scope != "custom_provider":
            return
        pos = self._resolve_cursor_pos(text_input.value)
        new_value = text_input.value[:pos] + char + text_input.value[pos:]
        self._text_cursor_pos = pos + len(char)
        self.set_current_text_input_value(new_value)

    def custom_provider_backspace(self) -> None:
        text_input = self.current_text_input()
        if text_input is None or text_input.scope != "custom_provider":
            return
        pos = self._resolve_cursor_pos(text_input.value)
        if pos == 0:
            return
        new_value = text_input.value[: pos - 1] + text_input.value[pos:]
        self._text_cursor_pos = pos - 1
        self.set_current_text_input_value(new_value)

    def custom_provider_paste(self, text: str) -> None:
        text_input = self.current_text_input()
        if text_input is None or text_input.scope != "custom_provider":
            return
        pasted_text = _normalize_panel_pasted_text(text)
        if not pasted_text:
            return
        if text_input.field_name == "api_key":
            self._text_cursor_pos = len(pasted_text)
            self.set_current_text_input_value(pasted_text)
            return
        pos = self._resolve_cursor_pos(text_input.value)
        new_value = text_input.value[:pos] + pasted_text + text_input.value[pos:]
        self._text_cursor_pos = pos + len(pasted_text)
        self.set_current_text_input_value(new_value)

    def custom_model_input(self, char: str) -> None:
        text_input = self.current_text_input()
        if text_input is None or text_input.scope != "custom_model":
            return
        pos = self._resolve_cursor_pos(text_input.value)
        new_value = text_input.value[:pos] + char + text_input.value[pos:]
        self._text_cursor_pos = pos + len(char)
        self.set_current_text_input_value(new_value)

    def custom_model_backspace(self) -> None:
        text_input = self.current_text_input()
        if text_input is None or text_input.scope != "custom_model":
            return
        pos = self._resolve_cursor_pos(text_input.value)
        if pos == 0:
            return
        new_value = text_input.value[: pos - 1] + text_input.value[pos:]
        self._text_cursor_pos = pos - 1
        self.set_current_text_input_value(new_value)

    def custom_model_paste(self, text: str) -> None:
        text_input = self.current_text_input()
        if text_input is None or text_input.scope != "custom_model":
            return
        pasted_text = _normalize_panel_pasted_text(text)
        if not pasted_text:
            return
        pos = self._resolve_cursor_pos(text_input.value)
        new_value = text_input.value[:pos] + pasted_text + text_input.value[pos:]
        self._text_cursor_pos = pos + len(pasted_text)
        self.set_current_text_input_value(new_value)

    def provider_edit_input(self, char: str) -> None:
        text_input = self.current_text_input()
        if text_input is None or text_input.scope != "provider_edit":
            return
        pos = self._resolve_cursor_pos(text_input.value)
        new_value = text_input.value[:pos] + char + text_input.value[pos:]
        self._text_cursor_pos = pos + len(char)
        self.set_current_text_input_value(new_value)

    def provider_edit_backspace(self) -> None:
        text_input = self.current_text_input()
        if text_input is None or text_input.scope != "provider_edit":
            return
        pos = self._resolve_cursor_pos(text_input.value)
        if pos == 0:
            return
        new_value = text_input.value[: pos - 1] + text_input.value[pos:]
        self._text_cursor_pos = pos - 1
        self.set_current_text_input_value(new_value)

    def provider_edit_paste(self, text: str) -> None:
        text_input = self.current_text_input()
        if text_input is None or text_input.scope != "provider_edit":
            return
        pasted_text = _normalize_panel_pasted_text(text)
        if not pasted_text:
            return
        if text_input.field_name == "api_key":
            self._text_cursor_pos = len(pasted_text)
            self.set_current_text_input_value(pasted_text)
            return
        pos = self._resolve_cursor_pos(text_input.value)
        new_value = text_input.value[:pos] + pasted_text + text_input.value[pos:]
        self._text_cursor_pos = pos + len(pasted_text)
        self.set_current_text_input_value(new_value)

    def current_text_input(self) -> ProviderPanelTextInput | None:
        if self._view == "provider_edit":
            item = self.current_item()
            if item is None:
                return None
            visible = self._provider_edit_visible_fields(item)
            field_name = visible[self._selected_provider_edit_field_index]
            if field_name == "api_base":
                return ProviderPanelTextInput(
                    scope="provider_edit",
                    field_name="api_base",
                    value=self._configured_provider_api_base(item),
                )
            if field_name == "api_key":
                return ProviderPanelTextInput(
                    scope="provider_edit",
                    field_name="api_key",
                    value=self._effective_provider_api_key(item),
                )
            return None

        if self._view == "custom_model":
            draft = self._editing_custom_model()
            if draft is None:
                return None
            field_name = CUSTOM_MODEL_FIELDS[self._selected_custom_model_field_index]
            if field_name == "model_id":
                return ProviderPanelTextInput(
                    scope="custom_model",
                    field_name="model_id",
                    value=draft.model_id,
                )
            return None

        if self._view != "custom_provider":
            return None

        draft = self._editing_custom_provider()
        if draft is None:
            return None
        field_name = CUSTOM_PROVIDER_FIELDS[self._selected_custom_field_index]
        if field_name == "provider_id":
            return ProviderPanelTextInput(
                scope="custom_provider",
                field_name="provider_id",
                value=draft.provider_id,
            )
        if field_name == "api_base":
            return ProviderPanelTextInput(
                scope="custom_provider",
                field_name="api_base",
                value=draft.api_base,
            )
        if field_name == "api_key":
            return ProviderPanelTextInput(
                scope="custom_provider",
                field_name="api_key",
                value=draft.api_key,
            )
        return None

    def set_current_text_input_value(self, value: str) -> bool:
        text_input = self.current_text_input()
        if text_input is None:
            return False

        if text_input.scope == "custom_provider":
            draft = self._editing_custom_provider()
            if draft is None:
                return False
            setattr(draft, text_input.field_name, value)
            self._request_repaint()
            return True

        if text_input.scope == "custom_model":
            draft = self._editing_custom_model()
            if draft is None:
                return False
            setattr(draft, text_input.field_name, value)
            self._request_repaint()
            return True

        item = self.current_item()
        if item is None:
            return False
        connection = self._provider_connection(item, create=True)
        setattr(connection, text_input.field_name, value)
        self._prune_provider_connection(item)
        self._prune_draft(item.provider_id)
        self._request_repaint()
        return True

    def _resolve_cursor_pos(self, value: str) -> int:
        if self._text_cursor_pos is None:
            return len(value)
        return max(0, min(len(value), self._text_cursor_pos))

    def _resolve_cursor_pos_or_none(self) -> int | None:
        text_input = self.current_text_input()
        if text_input is None:
            return None
        return self._resolve_cursor_pos(text_input.value)

    def text_cursor_left(self) -> None:
        text_input = self.current_text_input()
        if text_input is None:
            return
        pos = self._resolve_cursor_pos(text_input.value)
        if pos > 0:
            self._text_cursor_pos = pos - 1
            self._request_repaint()

    def text_cursor_right(self) -> None:
        text_input = self.current_text_input()
        if text_input is None:
            return
        pos = self._resolve_cursor_pos(text_input.value)
        if pos < len(text_input.value):
            self._text_cursor_pos = pos + 1
            self._request_repaint()

    def text_cursor_home(self) -> None:
        text_input = self.current_text_input()
        if text_input is None:
            return
        self._text_cursor_pos = 0
        self._request_repaint()

    def text_cursor_end(self) -> None:
        text_input = self.current_text_input()
        if text_input is None:
            return
        self._text_cursor_pos = len(text_input.value)
        self._request_repaint()

    def custom_provider_space(self) -> None:
        draft = self._editing_custom_provider()
        if draft is None:
            return
        field_name = CUSTOM_PROVIDER_FIELDS[self._selected_custom_field_index]
        if field_name == "enabled":
            self._hide_api_key_reveal()
            draft.enabled = not draft.enabled
            self._request_repaint()

    def custom_model_space(self) -> None:
        self._activate_custom_model_field()

    def provider_edit_space(self) -> None:
        item = self.current_item()
        if item is None:
            return
        visible = self._provider_edit_visible_fields(item)
        field_name = visible[self._selected_provider_edit_field_index]
        if field_name == "enabled":
            self._toggle_enabled(item)
        if field_name == "auth_style":
            self._cycle_auth_style(item)

    def toggle_api_key_reveal(self) -> None:
        if not self._can_reveal_api_key():
            return
        self._api_key_visibility_override = not self._is_api_key_visible()
        self._request_repaint()

    def reveal_custom_provider_api_key(self) -> None:
        self.toggle_api_key_reveal()

    def current_list_entry(self) -> ProviderListEntry | None:
        entries = self._visible_list_entries() if self._view == "list" else self._all_list_entries()
        for entry in entries:
            if entry.key == self._selected_key:
                return entry
        return self._preferred_list_entry(entries)

    def current_item(self) -> ProviderPanelItem | None:
        if self._view == "custom_provider" or self._selected_key is None:
            return None
        for item in self._snapshot.items:
            if item.key == self._selected_key:
                return item
        return None

    def current_model(self) -> ProviderPanelModelItem | None:
        entry = self.current_model_entry()
        return None if entry is None else entry.model

    def current_model_entry(self) -> ProviderModelListEntry | None:
        item = self.current_item()
        if item is None:
            return None
        return self._selected_model_entry(item)

    def _capture_save_restore_state(self) -> ProviderPanelSaveRestoreState:
        detail_actions = self._detail_actions()
        detail_action = None
        if detail_actions:
            detail_action = detail_actions[max(0, min(self._selected_action_index, len(detail_actions) - 1))][0]

        model_detail_actions = self._model_detail_actions()
        model_detail_action = None
        if model_detail_actions:
            model_detail_action = model_detail_actions[
                max(0, min(self._selected_model_detail_action_index, len(model_detail_actions) - 1))
            ][0]

        feature_choice = None
        if self._view == "model_features":
            features = self._visible_feature_choices()
            if features:
                feature_choice = features[max(0, min(self._selected_feature_index, len(features) - 1))]

        family_choice = None
        if self._view in {"custom_provider_family", "provider_edit_family"}:
            families = self._visible_family_options()
            if families:
                family_choice = families[max(0, min(self._selected_family_index, len(families) - 1))]

        selected_custom_provider_id = None
        editing_draft = self._editing_custom_provider()
        if editing_draft is not None:
            selected_custom_provider_id = editing_draft.provider_id.strip() or None
        elif self._selected_key is not None:
            selected_draft = self._custom_provider_drafts.get(self._selected_key)
            if selected_draft is not None:
                selected_custom_provider_id = selected_draft.provider_id.strip() or None

        item = self.current_item()
        model = self.current_model()
        return ProviderPanelSaveRestoreState(
            view=self._view,
            selected_key=self._selected_key,
            provider_id=item.provider_id if item is not None else None,
            model_id=model.model_id if model is not None else None,
            detail_action=detail_action,
            model_detail_action=model_detail_action,
            feature_choice=feature_choice,
            family_choice=family_choice,
            selected_custom_provider_id=selected_custom_provider_id,
            provider_edit_field_index=self._selected_provider_edit_field_index,
            custom_field_index=self._selected_custom_field_index,
            custom_model_field_index=self._selected_custom_model_field_index,
        )

    def _restore_save_restore_state(self, state: ProviderPanelSaveRestoreState) -> None:
        self._selected_action_index = 0
        self._selected_model_index = 0
        self._model_window_start = 0
        self._selected_model_detail_action_index = 0
        self._selected_feature_index = 0
        self._selected_provider_edit_field_index = state.provider_edit_field_index
        self._selected_custom_field_index = state.custom_field_index
        self._selected_custom_model_field_index = state.custom_model_field_index
        self._selected_family_index = 0

        restored_custom_provider = (
            state.selected_custom_provider_id
            if state.selected_custom_provider_id
            and any(item.provider_id == state.selected_custom_provider_id for item in self._snapshot.items)
            else None
        )
        if state.view in {"custom_provider", "custom_provider_family"} and restored_custom_provider:
            self._selected_key = restored_custom_provider
            self._view = "detail"
        elif state.view == "custom_model":
            self._selected_key = state.provider_id or state.selected_key
            self._view = "models"
        else:
            self._selected_key = restored_custom_provider or state.provider_id or state.selected_key
            self._view = state.view

        self._ensure_selection()
        self._restore_model_selection(state.model_id)
        self._restore_detail_action_selection(state.detail_action)
        self._restore_model_detail_action_selection(state.model_detail_action)
        self._restore_feature_selection(state.feature_choice)
        self._restore_family_selection(state.family_choice)
        self._ensure_selection()

    def _restore_model_selection(self, model_id: str | None) -> None:
        if model_id is None:
            return
        item = self.current_item()
        entries = self._visible_model_entries(item) if item is not None else ()
        for index, entry in enumerate(entries):
            if entry.model is not None and entry.model.model_id == model_id:
                self._selected_model_index = index
                return

    def _restore_model_selection_by_entry_key(self, entry_key: str | None) -> None:
        if entry_key is None:
            return
        item = self.current_item()
        entries = self._visible_model_entries(item) if item is not None else ()
        for index, entry in enumerate(entries):
            if entry.key == entry_key:
                self._selected_model_index = index
                return

    def _restore_detail_action_selection(self, action: str | None) -> None:
        if self._view != "detail" or action is None:
            return
        actions = self._detail_actions()
        for index, (action_key, _label) in enumerate(actions):
            if action_key == action:
                self._selected_action_index = index
                return

    def _restore_model_detail_action_selection(self, action: str | None) -> None:
        if self._view != "model_detail" or action is None:
            return
        actions = self._model_detail_actions()
        for index, (action_key, _label) in enumerate(actions):
            if action_key == action:
                self._selected_model_detail_action_index = index
                return

    def _restore_feature_selection(self, feature: ModelFeature | None) -> None:
        if self._view != "model_features" or feature is None:
            return
        features = self._visible_feature_choices()
        for index, choice in enumerate(features):
            if choice == feature:
                self._selected_feature_index = index
                return

    def _restore_family_selection(self, family: str | None) -> None:
        if self._view not in {"custom_provider_family", "provider_edit_family"} or family is None:
            return
        families = self._visible_family_options()
        for index, option in enumerate(families):
            if option == family:
                self._selected_family_index = index
                return

    def _render_state_key(self, *, width: int, height: int, toast_text: str) -> tuple[object, ...]:
        return (
            width,
            height,
            toast_text,
            self._snapshot,
            tuple(
                sorted(
                    (
                        provider_id,
                        draft.enabled,
                        draft.model_ids,
                        None
                        if draft.provider_connection is None
                        else (
                            draft.provider_connection.family,
                            draft.provider_connection.api_base,
                            draft.provider_connection.api_key,
                            draft.provider_connection.auth_style,
                        ),
                        tuple(sorted(draft.model_enabled_overrides.items())),
                        tuple(sorted((key, tuple(value)) for key, value in draft.model_feature_overrides.items())),
                        tuple(sorted(draft.model_mode_overrides.items())),
                        draft.deleted,
                    )
                    for provider_id, draft in self._drafts.items()
                )
            ),
            tuple(
                sorted(
                    (
                        key,
                        draft.provider_id,
                        draft.family,
                        draft.api_base,
                        draft.api_key,
                        draft.enabled,
                    )
                    for key, draft in self._custom_provider_drafts.items()
                )
            ),
            tuple(
                sorted(
                    (
                        key,
                        draft.provider_id,
                        draft.model_id,
                        draft.enabled,
                        tuple(draft.features or ()),
                        draft.mode,
                    )
                    for key, draft in self._custom_model_drafts.items()
                )
            ),
            self._provider_search.query,
            self._provider_search.active,
            self._model_search.query,
            self._model_search.active,
            self._feature_search.query,
            self._feature_search.active,
            self._family_search.query,
            self._family_search.active,
            self._selected_key,
            self._editing_custom_provider_key,
            self._editing_custom_model_key,
            self._view,
            self._selected_action_index,
            self._selected_model_index,
            self._model_window_start,
            self._selected_model_detail_action_index,
            self._selected_feature_index,
            self._selected_provider_edit_field_index,
            self._selected_custom_field_index,
            self._selected_custom_model_field_index,
            self._selected_family_index,
            self._custom_provider_counter,
            self._custom_model_counter,
            self._api_key_visibility_override,
            self._text_cursor_pos,
        )

    def _cached_render(self, *, width: int, height: int, toast_text: str) -> FormattedText | None:
        key = self._render_state_key(width=width, height=height, toast_text=toast_text)
        if key != self._render_cache_key:
            return None
        return self._render_cache_value

    def _store_render_cache(
        self,
        *,
        width: int,
        height: int,
        toast_text: str,
        rendered: FormattedText,
    ) -> None:
        self._render_cache_key = self._render_state_key(width=width, height=height, toast_text=toast_text)
        self._render_cache_value = rendered
        self._render_cache_line_count = _formatted_text_line_count(rendered)

    def render(self, *, width: int, height: int, toast_text: str = "") -> FormattedText:
        cached = self._cached_render(width=width, height=height, toast_text=toast_text)
        if cached is not None:
            return cached
        if self._view == "model_features":
            rendered = self._render_model_features(width=width, height=height, toast_text=toast_text)
            self._store_render_cache(width=width, height=height, toast_text=toast_text, rendered=rendered)
            return rendered
        if self._view == "model_detail":
            rendered = self._render_model_detail(width=width, height=height, toast_text=toast_text)
            self._store_render_cache(width=width, height=height, toast_text=toast_text, rendered=rendered)
            return rendered
        if self._view == "provider_edit":
            rendered = self._render_provider_edit(width=width, height=height, toast_text=toast_text)
            self._store_render_cache(width=width, height=height, toast_text=toast_text, rendered=rendered)
            return rendered
        if self._view == "provider_edit_family":
            rendered = self._render_provider_edit_family(width=width, height=height, toast_text=toast_text)
            self._store_render_cache(width=width, height=height, toast_text=toast_text, rendered=rendered)
            return rendered
        if self._view == "custom_provider_family":
            rendered = self._render_custom_provider_family(width=width, height=height, toast_text=toast_text)
            self._store_render_cache(width=width, height=height, toast_text=toast_text, rendered=rendered)
            return rendered
        if self._view == "custom_provider":
            rendered = self._render_custom_provider(width=width, height=height, toast_text=toast_text)
            self._store_render_cache(width=width, height=height, toast_text=toast_text, rendered=rendered)
            return rendered
        if self._view == "custom_model":
            rendered = self._render_custom_model(width=width, height=height, toast_text=toast_text)
            self._store_render_cache(width=width, height=height, toast_text=toast_text, rendered=rendered)
            return rendered
        if self._view == "detail":
            rendered = self._render_detail(width=width, height=height, toast_text=toast_text)
            self._store_render_cache(width=width, height=height, toast_text=toast_text, rendered=rendered)
            return rendered
        if self._view == "models":
            rendered = self._render_models(width=width, height=height, toast_text=toast_text)
            self._store_render_cache(width=width, height=height, toast_text=toast_text, rendered=rendered)
            return rendered
        rendered = self._render_list(width=width, height=height, toast_text=toast_text)
        self._store_render_cache(width=width, height=height, toast_text=toast_text, rendered=rendered)
        return rendered

    def preferred_height(self, *, width: int, max_height: int, toast_text: str = "") -> int:
        rendered = self.render(width=width, height=max_height, toast_text=toast_text)
        measured = self._render_cache_line_count or _formatted_text_line_count(rendered)
        return max(1, min(measured, max_height))

    def _ensure_selection(self) -> None:
        all_entries = self._all_list_entries()
        visible_entries = self._visible_list_entries()
        visible_keys = {entry.key for entry in visible_entries}
        all_keys = {entry.key for entry in all_entries}
        if self._view == "list":
            if not visible_entries:
                self._selected_key = None
            else:
                preferred = self._preferred_list_entry(visible_entries)
                if self._selected_key not in visible_keys:
                    self._selected_key = preferred.key if preferred is not None else None
                elif (
                    self._selected_key == CUSTOM_PROVIDER_ROW_KEY
                    and preferred is not None
                    and preferred.key != CUSTOM_PROVIDER_ROW_KEY
                ):
                    self._selected_key = preferred.key
        elif self._view == "custom_provider":
            if self._editing_custom_provider_key not in self._custom_provider_drafts:
                self._view = "list"
                preferred = self._preferred_list_entry(visible_entries)
                self._selected_key = preferred.key if preferred is not None else None
        elif self._view == "custom_provider_family":
            if self._editing_custom_provider_key not in self._custom_provider_drafts:
                self._view = "list"
                preferred = self._preferred_list_entry(visible_entries)
                self._selected_key = preferred.key if preferred is not None else None
        elif self._view == "custom_model":
            if self._editing_custom_model_key not in self._custom_model_drafts:
                self._view = "models"
        elif self._view == "provider_edit_family":
            if self._selected_key not in all_keys:
                self._view = "list"
                preferred = self._preferred_list_entry(visible_entries)
                self._selected_key = preferred.key if preferred is not None else None
        elif self._selected_key not in all_keys:
            self._view = "list"
            preferred = self._preferred_list_entry(visible_entries)
            self._selected_key = preferred.key if preferred is not None else None
        if self._view in {"custom_provider_family", "provider_edit_family"}:
            families = self._visible_family_options()
            if not families:
                self._selected_family_index = 0
            else:
                current_family = self._picker_family_value()
                if current_family in families:
                    self._selected_family_index = families.index(current_family)
                else:
                    if self._selected_family_index >= len(families):
                        self._selected_family_index = 0
                    else:
                        self._selected_family_index = min(self._selected_family_index, len(families) - 1)
        if self._view == "model_features":
            features = self._visible_feature_choices()
            if not features:
                self._selected_feature_index = 0
            else:
                self._selected_feature_index = min(self._selected_feature_index, len(features) - 1)
        if self._view == "provider_edit":
            item = self.current_item()
            visible = self._provider_edit_visible_fields(item) if item is not None else PROVIDER_EDIT_FIELDS
            self._selected_provider_edit_field_index = min(
                self._selected_provider_edit_field_index,
                len(visible) - 1,
            )
        if self._view == "custom_model":
            self._selected_custom_model_field_index = min(
                self._selected_custom_model_field_index,
                len(CUSTOM_MODEL_FIELDS) - 1,
            )
        if self._view in {"models", "model_detail", "model_features", "custom_model"}:
            item = self.current_item()
            entries = self._visible_model_entries(item) if item is not None else ()
            selectable_entries = tuple(entry for entry in entries if entry.model is not None or entry.kind == "custom_model")
            if not selectable_entries:
                self._selected_model_index = 0
                self._model_window_start = 0
                if self._view in {"model_detail", "model_features", "custom_model"}:
                    self._view = "models"
            else:
                self._selected_model_index = min(self._selected_model_index, len(selectable_entries) - 1)
                self._model_window_start = FixedWindowViewport.next_start(
                    total_items=len(selectable_entries),
                    focus_index=self._selected_model_index,
                    current_start=self._model_window_start,
                    max_visible=10,
                )
        if self._view == "model_detail":
            actions = self._model_detail_actions()
            if not actions:
                self._selected_model_detail_action_index = 0
            else:
                self._selected_model_detail_action_index = min(
                    self._selected_model_detail_action_index,
                    len(actions) - 1,
                )

    def _selected_list_index(self, entries: tuple[ProviderListEntry, ...]) -> int:
        if not entries:
            return 0
        for idx, entry in enumerate(entries):
            if entry.key == self._selected_key:
                return idx
        return 0

    def _preferred_list_entry(
        self,
        entries: tuple[ProviderListEntry, ...],
    ) -> ProviderListEntry | None:
        for kind in ("provider", "custom_provider_draft", "custom_provider"):
            for entry in entries:
                if entry.kind == kind:
                    return entry
        return None

    def _detail_actions(self) -> list[tuple[str, str]]:
        item = self.current_item()
        if item is None:
            return []
        if self._is_deleted(item):
            return [("delete", "Restore provider")]
        return [
            ("edit", "Edit provider"),
            ("models", "View models"),
            ("fetch", "Fetch models"),
            ("clear", "Clear models"),
            ("toggle_enabled", "Disable" if self._configured_enabled(item) else "Enable"),
            ("delete", "Delete provider"),
        ]

    def _model_detail_actions(self) -> list[tuple[str, str]]:
        item = self.current_item()
        model = self.current_model()
        if item is None or model is None:
            return []
        mode = self._current_model_mode(item, model) or "unknown"
        features = f"[{', '.join(model.features or ())}]" if model.features else "[]"
        return [
            ("toggle_enabled", f"active: {_model_active_value(model.enabled)}"),
            ("features", f"features: {features}"),
            ("cycle_mode", f"mode: {mode}"),
        ]

    def _render_list(self, *, width: int, height: int, toast_text: str) -> FormattedText:
        lines: list[PromptLocalPanelLine] = []
        focus_line: int | None = None
        if toast_text:
            lines.append((themed_style("subtle"), toast_text))
            lines.append(("", ""))
        PanelSearchRenderer.append_search_box(
            lines,
            width=width,
            state=self._provider_search,
            placeholder="providers",
        )
        lines.append((themed_style("text", bold=True), f"  Manage providers{self._dirty_suffix()}"))
        provider_count = len(self._snapshot.items) + len(self._custom_provider_drafts)
        lines.append((themed_style("inactive"), f"  {provider_count} provider" + ("s" if provider_count != 1 else "")))

        if self._snapshot.error:
            lines.append(("", ""))
            lines.append((themed_style("error"), f"  {self._snapshot.error}"))

        visible_entries = self._visible_list_entries()
        number_width = max(len(str(len(visible_entries))), 1)
        for index, entry in enumerate(visible_entries):
            focused = entry.key == self._selected_key
            prefix = "❯" if focused else " "
            num = str(index + 1).rjust(number_width)
            style = self._list_entry_style(entry)
            if entry.kind == "custom_provider":
                text = f"  {prefix} {num}. + Custom provider"
            elif entry.kind == "custom_provider_draft":
                configured = "enabled" if entry.enabled else "disabled"
                text = f"  {prefix} {num}. {entry.provider_id} · draft · {entry.family or 'openai'} · {configured}"
            else:
                text = (
                    f"  {prefix} {num}. {entry.provider_id} · {entry.status} · {entry.family or 'openai'} "
                    f"· {entry.model_count} models · {entry.enabled_model_count} active"
                )
            lines.append((style if not focused else themed_style("accent", bold=True), text))
            if focused:
                focus_line = len(lines) - 1

        if provider_count == 0 and not visible_entries:
            lines.append(("", ""))
            lines.append((themed_style("subtle"), "  No providers configured"))
        elif not visible_entries:
            lines.append(("", ""))
            lines.append((themed_style("subtle"), "  No matching providers"))
        hint = "↑↓ to navigate · Enter to inspect · Esc to cancel"
        if self.has_changes:
            hint = "↑↓ to navigate · Enter to inspect · / to search · Ctrl-S to save · Esc to discard"
        else:
            hint = "↑↓ to navigate · Enter to inspect · / to search · Esc to cancel"
        return _compose_panel(
            width=width,
            height=height,
            input_frame=self._input_frame,
            lines=lines,
            hint=hint,
            focus_line=focus_line,
            pinned_top_line_count=SEARCH_BOX_LINE_COUNT,
        )

    def _render_detail(self, *, width: int, height: int, toast_text: str) -> FormattedText:
        item = self.current_item()
        lines: list[PromptLocalPanelLine] = []
        focus_line: int | None = None
        if toast_text:
            lines.append((themed_style("subtle"), toast_text))
            lines.append(("", ""))
        if item is None:
            lines.append((themed_style("subtle"), "  No provider selected"))
            return _compose_panel(
                width=width,
                height=height,
                input_frame=self._input_frame,
                lines=lines,
                hint="Esc to back",
            )

        lines.append((themed_style("text", bold=True), f"  {item.provider_id}{self._dirty_suffix()}"))
        lines.append(("", ""))
        lines.append((themed_style("inactive"), f"  Status: {self._status_text(item)}"))
        lines.append((themed_style("inactive"), f"  Scope: {item.source_scope}"))
        lines.append((themed_style("inactive"), f"  Family: {self._effective_provider_family(item)}"))
        base_url_label = self._provider_base_url_label(item)
        if base_url_label:
            lines.append((themed_style("inactive"), f"  Base URL: {base_url_label}"))
        lines.append((
            themed_style("inactive"),
            f"  API Key: {self._provider_api_key_label(item)}",
        ))
        lines.append((
            themed_style("inactive"),
            f"  Models: {len(self._effective_models(item))} · {self._enabled_model_count(item)} active",
        ))
        lines.append(("", ""))
        for index, (_action, label) in enumerate(self._detail_actions(), start=1):
            focused = self._selected_action_index == index - 1
            prefix = "❯" if focused else " "
            style = themed_style("accent", bold=True) if focused else themed_style("inactive")
            lines.append((style, f"  {prefix} {index}. {label}"))
            if focused:
                focus_line = len(lines) - 1
        return _compose_panel(
            width=width,
            height=height,
            input_frame=self._input_frame,
            lines=lines,
            hint="↑↓ to navigate · Enter to select · Ctrl-S to save · Esc to back",
            focus_line=focus_line,
        )

    def _render_provider_edit(self, *, width: int, height: int, toast_text: str) -> FormattedText:
        item = self.current_item()
        lines: list[PromptLocalPanelLine] = []
        focus_line: int | None = None
        if toast_text:
            lines.append((themed_style("subtle"), toast_text))
            lines.append(("", ""))
        if item is None:
            lines.append((themed_style("subtle"), "  No provider selected"))
            return _compose_panel(
                width=width,
                height=height,
                input_frame=self._input_frame,
                lines=lines,
                hint="Esc to back",
            )

        lines.append((themed_style("text", bold=True), f"  Edit provider: {item.provider_id}{self._dirty_suffix()}"))
        lines.append((themed_style("inactive"), "  User scope"))
        lines.append(("", ""))
        lines.append((themed_style("inactive"), f"  Provider ID: {item.provider_id}"))
        lines.append(("", ""))

        visible = self._provider_edit_visible_fields(item)
        for index, field_name in enumerate(visible):
            focused = index == self._selected_provider_edit_field_index
            prefix = "❯" if focused else " "
            style = themed_style("accent", bold=True) if focused else themed_style("inactive")
            text_fragments = self._provider_edit_text_fragments(item, field_name, style, focused)
            label_text = f"  {prefix} {_custom_field_label(field_name)}: "
            if text_fragments is not None:
                line_fragments: list[tuple[str, str]] = [(style, label_text)]
                line_fragments.extend(text_fragments)
                lines.append(line_fragments)
            else:
                lines.append((
                    style,
                    f"{label_text}{self._provider_edit_field_value(item, field_name, focused)}",
                ))
            if focused:
                focus_line = len(lines) - 1

        current_field = visible[self._selected_provider_edit_field_index]
        hint = "↑↓ to navigate · Type to edit · Enter to toggle/select · Ctrl-S to save · Esc to back"
        if current_field == "api_key":
            hint = "↑↓ to navigate · Type to edit · Enter to toggle/select · Ctrl-Y toggle key · Ctrl-S to save · Esc to back"
        elif current_field == "auth_style":
            hint = "↑↓ to navigate · Enter/Space to cycle · Ctrl-S to save · Esc to back"
        return _compose_panel(
            width=width,
            height=height,
            input_frame=self._input_frame,
            lines=lines,
            hint=hint,
            focus_line=focus_line,
        )

    def _render_provider_edit_family(
        self,
        *,
        width: int,
        height: int,
        toast_text: str,
    ) -> FormattedText:
        item = self.current_item()
        lines: list[PromptLocalPanelLine] = []
        focus_line: int | None = None
        if toast_text:
            lines.append((themed_style("subtle"), toast_text))
            lines.append(("", ""))
        if item is None:
            lines.append((themed_style("subtle"), "  No provider selected"))
            return _compose_panel(
                width=width,
                height=height,
                input_frame=self._input_frame,
                lines=lines,
                hint="Esc to back",
            )

        PanelSearchRenderer.append_search_box(
            lines,
            width=width,
            state=self._family_search,
            placeholder="families",
        )
        lines.append((themed_style("text", bold=True), f"  Choose family for {item.provider_id}{self._dirty_suffix()}"))
        lines.append((
            themed_style("inactive"),
            f"  {len(self._visible_family_options())} shown · {len(CUSTOM_PROVIDER_FAMILIES)} supported",
        ))
        lines.append(("", ""))

        families = self._visible_family_options()
        current_family = self._effective_provider_family(item)
        if not families:
            lines.append((themed_style("subtle"), "  No matching families"))
        else:
            for index, family in enumerate(families):
                focused = index == self._selected_family_index
                is_current = family == current_family
                prefix = "❯ " if focused else "  "
                marker = "● " if is_current else "  "
                style = themed_style("accent", bold=True) if focused else (
                    themed_style("success") if is_current else themed_style("inactive")
                )
                lines.append((style, f"  {prefix}{marker}{family}"))
                if focused:
                    focus_line = len(lines) - 1

        return _compose_panel(
            width=width,
            height=height,
            input_frame=self._input_frame,
            lines=lines,
            hint="↑↓ to navigate · Enter to confirm · / to search · Esc to back",
            focus_line=focus_line,
            pinned_top_line_count=SEARCH_BOX_LINE_COUNT,
        )

    def _render_models(self, *, width: int, height: int, toast_text: str) -> FormattedText:
        item = self.current_item()
        lines: list[PromptLocalPanelLine] = []
        focus_line: int | None = None
        if toast_text:
            lines.append((themed_style("subtle"), toast_text))
            lines.append(("", ""))
        if item is None:
            lines.append((themed_style("subtle"), "  No provider selected"))
            return _compose_panel(
                width=width,
                height=height,
                input_frame=self._input_frame,
                lines=lines,
                hint="Esc to back",
            )
        PanelSearchRenderer.append_search_box(
            lines,
            width=width,
            state=self._model_search,
            placeholder="models",
        )
        lines.append((themed_style("text", bold=True), f"  Models for {item.provider_id}{self._dirty_suffix()}"))
        entries = self._visible_model_entries(item)
        model_entries = tuple(entry for entry in entries if entry.model is not None)
        lines.append((
            themed_style("inactive"),
            (
                f"  {len(model_entries)} model"
                + ("s" if len(model_entries) != 1 else "")
                + f" · {self._enabled_model_count(item)} active"
            ),
        ))
        lines.append(("", ""))
        has_above = False
        has_below = False
        first_item_line_index: int | None = None
        if not entries:
            message = "  No models configured"
            if self._model_search.has_query:
                message = "  No matching models"
            lines.append((themed_style("subtle"), message))
        else:
            number_width = max(len(str(len(entries))), 1)
            windowed_entries, _window_start, has_above, has_below = FixedWindowViewport.slice_items(
                list(entries),
                focus_index=self._selected_model_index,
                current_start=self._model_window_start,
                max_visible=10,
            )
            for index, entry in windowed_entries:
                if first_item_line_index is None:
                    first_item_line_index = len(lines)
                focused = self._selected_model_index == index
                prefix_style = themed_style("accent", bold=True) if focused else themed_style("inactive")
                number_style = themed_style("accent", bold=True) if focused else themed_style("inactive")
                if entry.kind == "custom_model":
                    label_style = themed_style("accent", bold=True) if focused else themed_style("accent")
                    lines.append(
                        [
                            ("", "  "),
                            (prefix_style, "❯ " if focused else "  "),
                            (number_style, f"{index + 1:>{number_width}}. "),
                            (label_style, "+ Custom model"),
                        ]
                    )
                else:
                    model = entry.model
                    assert model is not None
                    status = _model_status_text(model.enabled)
                    label_style = (
                        themed_style("accent", bold=True)
                        if focused
                        else (themed_style("success") if model.enabled else themed_style("inactive"))
                    )
                    status_style = themed_style("success") if model.enabled else themed_style("inactive")
                    draft_suffix = " · draft" if model.draft_key is not None else ""
                    lines.append(
                        [
                            ("", "  "),
                            (prefix_style, "❯ " if focused else "  "),
                            (number_style, f"{index + 1:>{number_width}}. "),
                            (label_style, self._model_list_entry_label(entry)),
                            (themed_style("subtle"), " · "),
                            (status_style, status),
                            (themed_style("subtle"), draft_suffix),
                        ]
                    )
                if focused:
                    focus_line = len(lines) - 1
        return _compose_panel(
            width=width,
            height=height,
            input_frame=self._input_frame,
            lines=lines,
            hint="↑↓ to navigate · Enter to inspect · / to search · Ctrl-S to save · Esc to back",
            focus_line=focus_line,
            hidden_above=has_above if entries else False,
            hidden_below=has_below if entries else False,
            pinned_top_line_count=first_item_line_index if first_item_line_index is not None else SEARCH_BOX_LINE_COUNT,
        )

    def _render_custom_model(self, *, width: int, height: int, toast_text: str) -> FormattedText:
        item = self.current_item()
        draft = self._editing_custom_model()
        lines: list[PromptLocalPanelLine] = []
        focus_line: int | None = None
        if toast_text:
            lines.append((themed_style("subtle"), toast_text))
            lines.append(("", ""))
        if item is None or draft is None:
            lines.append((themed_style("subtle"), "  No custom model selected"))
            return _compose_panel(
                width=width,
                height=height,
                input_frame=self._input_frame,
                lines=lines,
                hint="Esc to back",
            )

        lines.append((themed_style("text", bold=True), f"  Custom model for {item.provider_id}{self._dirty_suffix()}"))
        lines.append((themed_style("inactive"), "  User scope"))
        lines.append(("", ""))
        for index, field_name in enumerate(CUSTOM_MODEL_FIELDS):
            focused = index == self._selected_custom_model_field_index
            prefix = "❯" if focused else " "
            style = themed_style("accent", bold=True) if focused else themed_style("inactive")
            text_fragments = self._custom_model_text_fragments(draft, field_name, style, focused)
            label_text = f"  {prefix} {_custom_field_label(field_name)}: "
            if text_fragments is not None:
                line_fragments: list[tuple[str, str]] = [(style, label_text)]
                line_fragments.extend(text_fragments)
                lines.append(line_fragments)
            else:
                lines.append((style, f"{label_text}{self._custom_model_field_value(draft, field_name, focused)}"))
            if focused:
                focus_line = len(lines) - 1
        validation_error = self._custom_model_validation_error(draft)
        if validation_error is not None:
            lines.append(("", ""))
            lines.append((themed_style("warning"), f"  {validation_error}"))
        current_field = CUSTOM_MODEL_FIELDS[self._selected_custom_model_field_index]
        hint = "↑↓ to navigate · Enter to toggle/select · Ctrl-S to save · Esc to back"
        if current_field == "model_id":
            hint = "↑↓ to navigate · Type to edit · Ctrl-S to save · Esc to back"
        elif current_field == "mode":
            hint = "↑↓ to navigate · Enter/Space to cycle · Ctrl-S to save · Esc to back"
        return _compose_panel(
            width=width,
            height=height,
            input_frame=self._input_frame,
            lines=lines,
            hint=hint,
            focus_line=focus_line,
        )

    def _render_custom_provider(self, *, width: int, height: int, toast_text: str) -> FormattedText:
        draft = self._editing_custom_provider()
        lines: list[PromptLocalPanelLine] = []
        focus_line: int | None = None
        if toast_text:
            lines.append((themed_style("subtle"), toast_text))
            lines.append(("", ""))
        if draft is None:
            lines.append((themed_style("subtle"), "  No custom provider selected"))
            return _compose_panel(
                width=width,
                height=height,
                input_frame=self._input_frame,
                lines=lines,
                hint="Esc to back",
            )

        lines.append((themed_style("text", bold=True), f"  Custom provider{self._dirty_suffix()}"))
        lines.append((themed_style("inactive"), "  User scope · fetch models after saving"))
        lines.append(("", ""))
        for index, field_name in enumerate(CUSTOM_PROVIDER_FIELDS):
            focused = index == self._selected_custom_field_index
            prefix = "❯" if focused else " "
            style = themed_style("accent", bold=True) if focused else themed_style("inactive")
            text_fragments = self._custom_text_fragments(draft, field_name, style, focused)
            label_text = f"  {prefix} {_custom_field_label(field_name)}: "
            if text_fragments is not None:
                line_fragments: list[tuple[str, str]] = [(style, label_text)]
                line_fragments.extend(text_fragments)
                lines.append(line_fragments)
            else:
                lines.append((style, f"{label_text}{self._custom_field_value(draft, field_name, focused)}"))
            if focused:
                focus_line = len(lines) - 1
        validation_error = self._custom_provider_validation_error(draft)
        if validation_error is not None:
            lines.append(("", ""))
            lines.append((themed_style("warning"), f"  {validation_error}"))
        hint = "↑↓ to navigate · Type to edit · Enter to toggle/select · Ctrl-S to save · Esc to back"
        if CUSTOM_PROVIDER_FIELDS[self._selected_custom_field_index] == "api_key":
            hint = "↑↓ to navigate · Type to edit · Enter to toggle/select · Ctrl-Y toggle key · Ctrl-S to save · Esc to back"
        return _compose_panel(
            width=width,
            height=height,
            input_frame=self._input_frame,
            lines=lines,
            hint=hint,
            focus_line=focus_line,
        )

    def _render_custom_provider_family(
        self,
        *,
        width: int,
        height: int,
        toast_text: str,
    ) -> FormattedText:
        draft = self._editing_custom_provider()
        lines: list[PromptLocalPanelLine] = []
        focus_line: int | None = None
        if toast_text:
            lines.append((themed_style("subtle"), toast_text))
            lines.append(("", ""))
        if draft is None:
            lines.append((themed_style("subtle"), "  No custom provider selected"))
            return _compose_panel(
                width=width,
                height=height,
                input_frame=self._input_frame,
                lines=lines,
                hint="Esc to back",
            )

        PanelSearchRenderer.append_search_box(
            lines,
            width=width,
            state=self._family_search,
            placeholder="families",
        )
        lines.append((themed_style("text", bold=True), f"  Choose family{self._dirty_suffix()}"))
        lines.append((themed_style("inactive"), f"  {len(self._visible_family_options())} shown · {len(CUSTOM_PROVIDER_FAMILIES)} supported"))
        lines.append(("", ""))

        families = self._visible_family_options()
        if not families:
            lines.append((themed_style("subtle"), "  No matching families"))
        else:
            for index, family in enumerate(families):
                focused = index == self._selected_family_index
                is_current = family == draft.family
                prefix = "❯ " if focused else "  "
                marker = "● " if is_current else "  "
                style = themed_style("accent", bold=True) if focused else (
                    themed_style("success") if is_current else themed_style("inactive")
                )
                lines.append((style, f"  {prefix}{marker}{family}"))
                if focused:
                    focus_line = len(lines) - 1

        return _compose_panel(
            width=width,
            height=height,
            input_frame=self._input_frame,
            lines=lines,
            hint="↑↓ to navigate · Enter to confirm · / to search · Esc to back",
            focus_line=focus_line,
            pinned_top_line_count=SEARCH_BOX_LINE_COUNT,
        )

    def _render_model_detail(self, *, width: int, height: int, toast_text: str) -> FormattedText:
        item = self.current_item()
        model = self.current_model()
        lines: list[PromptLocalPanelLine] = []
        focus_line: int | None = None
        if toast_text:
            lines.append((themed_style("subtle"), toast_text))
            lines.append(("", ""))
        if item is None or model is None:
            lines.append((themed_style("subtle"), "  No model selected"))
            return _compose_panel(
                width=width,
                height=height,
                input_frame=self._input_frame,
                lines=lines,
                hint="Esc to back",
            )

        card = self._build_model_card(item, model)
        litellm_key = card.get_litellm_key() or "unknown"
        mode = card.get_mode() or "unknown"
        context_window = _format_optional_int(card.get_context_window())
        max_output = _format_optional_int(card.get_max_tokens())
        capabilities = _format_csv(card.get_capability_labels(), fallback="none reported")
        config_features = _format_csv(model.features, fallback="none")
        extra_headers = _format_optional_count(model.model_options.extra_headers)
        thinking = "configured" if model.model_options.thinking is not None else "none"
        reasoning_effort = model.model_options.reasoning_effort or "inherit"
        verbosity = model.model_options.verbosity or "inherit"
        lines.append((themed_style("text", bold=True), f"  {model.model_id}{self._dirty_suffix()}"))
        lines.append(("", ""))
        lines.append((themed_style("inactive"), f"  Active: {_model_active_value(model.enabled)}"))
        lines.append((themed_style("inactive"), f"  Provider: {item.provider_id}"))
        lines.append((themed_style("inactive"), f"  Family: {self._effective_provider_family(item)}"))
        lines.append((themed_style("inactive"), f"  LiteLLM key: {litellm_key}"))
        lines.append((themed_style("inactive"), f"  Mode: {mode}"))
        lines.append((themed_style("inactive"), f"  Context window: {context_window}"))
        lines.append((themed_style("inactive"), f"  Max output: {max_output}"))
        lines.append((themed_style("inactive"), f"  Capabilities: {capabilities}"))
        lines.append((themed_style("inactive"), f"  Config features: {config_features}"))
        lines.append((themed_style("inactive"), f"  Reasoning effort: {reasoning_effort}"))
        lines.append((themed_style("inactive"), f"  Verbosity: {verbosity}"))
        lines.append((themed_style("inactive"), f"  Thinking: {thinking}"))
        lines.append((themed_style("inactive"), f"  Extra headers: {extra_headers}"))
        base_url_label = self._provider_base_url_label(item)
        if base_url_label:
            lines.append((themed_style("inactive"), f"  Base URL: {base_url_label}"))
        for index, (_action, label) in enumerate(self._model_detail_actions(), start=1):
            focused = self._selected_model_detail_action_index == index - 1
            prefix = "❯" if focused else " "
            style = themed_style("accent", bold=True) if focused else themed_style("inactive")
            lines.append((style, f"  {prefix} {index}. {label}"))
            if focused:
                focus_line = len(lines) - 1
        hint = "↑↓ navigate · Enter select/cycle · Ctrl-S save · Esc back"
        actions = self._model_detail_actions()
        if actions and actions[self._selected_model_detail_action_index][0] == "cycle_mode":
            hint = f"{hint} · Switch mode only if you understand the consequences"
        return _compose_panel(
            width=width,
            height=height,
            input_frame=self._input_frame,
            lines=lines,
            hint=hint,
            focus_line=focus_line,
        )

    def _render_model_features(self, *, width: int, height: int, toast_text: str) -> FormattedText:
        item = self.current_item()
        model = self.current_model()
        lines: list[PromptLocalPanelLine] = []
        focus_line: int | None = None
        if toast_text:
            lines.append((themed_style("subtle"), toast_text))
            lines.append(("", ""))
        if item is None or model is None:
            lines.append((themed_style("subtle"), "  No model selected"))
            return _compose_panel(
                width=width,
                height=height,
                input_frame=self._input_frame,
                lines=lines,
                hint="Esc to back",
            )

        PanelSearchRenderer.append_search_box(
            lines,
            width=width,
            state=self._feature_search,
            placeholder="features",
        )
        lines.append((themed_style("text", bold=True), f"  Features for {model.model_id}{self._dirty_suffix()}"))
        lines.append((themed_style("inactive"), f"  {len(tuple(model.features or ()))} selected · {len(MODEL_FEATURE_CHOICES)} available"))
        lines.append(("", ""))
        features = self._visible_feature_choices()
        selected = set(model.features or ())
        if not features:
            lines.append((themed_style("subtle"), "  No matching features"))
        else:
            for index, feature in enumerate(features, start=1):
                focused = self._selected_feature_index == index - 1
                prefix = "❯" if focused else "·"
                marker = "[x]" if feature in selected else "[ ]"
                style = themed_style("accent", bold=True) if focused else (
                    themed_style("success") if feature in selected else themed_style("inactive")
                )
                lines.append((style, f"  {prefix} {index}. {marker} {feature}"))
                if focused:
                    focus_line = len(lines) - 1
        return _compose_panel(
            width=width,
            height=height,
            input_frame=self._input_frame,
            lines=lines,
            hint="↑↓ to navigate · Space/Enter to toggle · / to search · Ctrl-S to save · Esc to back",
            focus_line=focus_line,
            pinned_top_line_count=SEARCH_BOX_LINE_COUNT,
        )

    def _draft(self, provider_id: str) -> ProviderPanelDraft:
        draft = self._drafts.get(provider_id)
        if draft is None:
            draft = ProviderPanelDraft()
            self._drafts[provider_id] = draft
        return draft

    def _dirty_suffix(self) -> str:
        return " *" if self.has_changes else ""

    def _prune_draft(self, provider_id: str) -> None:
        draft = self._drafts.get(provider_id)
        if draft is not None and not draft.has_changes:
            self._drafts.pop(provider_id, None)

    def _effective_provider_family(self, item: ProviderPanelItem) -> str:
        draft = self._drafts.get(item.provider_id)
        if draft is not None and draft.provider_connection is not None:
            return draft.provider_connection.family
        return item.family

    def _provider_edit_visible_fields(self, item: ProviderPanelItem) -> tuple[str, ...]:
        family = self._effective_provider_family(item)
        if family == "anthropic":
            return PROVIDER_EDIT_FIELDS
        return tuple(f for f in PROVIDER_EDIT_FIELDS if f != "auth_style")

    def _effective_auth_style(self, item: ProviderPanelItem) -> str:
        draft = self._drafts.get(item.provider_id)
        if draft is not None and draft.provider_connection is not None:
            return draft.provider_connection.auth_style
        if item.auth_style is not None:
            return item.auth_style
        return "x_api_key"

    def _cycle_auth_style(self, item: ProviderPanelItem) -> None:
        connection = self._provider_connection(item, create=True)
        current = connection.auth_style
        current_index = AUTH_STYLE_CHOICES.index(current) if current in AUTH_STYLE_CHOICES else 0
        next_index = (current_index + 1) % len(AUTH_STYLE_CHOICES)
        connection.auth_style = AUTH_STYLE_CHOICES[next_index]
        self._prune_provider_connection(item)
        self._prune_draft(item.provider_id)
        self._request_repaint()

    def _configured_provider_api_base(self, item: ProviderPanelItem) -> str:
        draft = self._drafts.get(item.provider_id)
        if draft is not None and draft.provider_connection is not None:
            return draft.provider_connection.api_base
        return item.api_base or ""

    def _resolved_provider_api_base(self, item: ProviderPanelItem) -> str:
        draft = self._drafts.get(item.provider_id)
        if draft is not None and draft.provider_connection is not None:
            return (
                ProviderConfigService.resolve_api_base(
                    item.provider_id,
                    draft.provider_connection.family,
                    draft.provider_connection.api_base.strip() or None,
                )
                or ""
            )
        return item.resolved_api_base or item.api_base or ""

    def _uses_litellm_managed_runtime_api_base(self, item: ProviderPanelItem) -> bool:
        return ProviderConfigService.uses_litellm_managed_runtime_api_base(
            item.provider_id,
            self._effective_provider_family(item),
            self._configured_provider_api_base(item) or None,
        )

    def _provider_base_url_label(self, item: ProviderPanelItem) -> str:
        return self._configured_provider_api_base(item)

    def _provider_api_key_label(self, item: ProviderPanelItem) -> str:
        if self._effective_provider_api_key(item):
            return "configured"
        if ProviderConfigService.credentials_managed_by_litellm(
            item.provider_id,
            self._effective_provider_family(item),
        ):
            return "managed by LiteLLM"
        return "none"

    def _effective_provider_api_key(self, item: ProviderPanelItem) -> str:
        draft = self._drafts.get(item.provider_id)
        if draft is not None and draft.provider_connection is not None:
            return draft.provider_connection.api_key
        return item.api_key or ""

    def _configured_enabled(self, item: ProviderPanelItem) -> bool:
        if self._is_deleted(item):
            return False
        draft = self._drafts.get(item.provider_id)
        if draft is None or draft.enabled is None:
            return item.enabled
        return draft.enabled

    def _effective_enabled(self, item: ProviderPanelItem) -> bool:
        if self._is_deleted(item):
            return False
        enabled = self._configured_enabled(item)
        return (
            bool(enabled)
            and ProviderConfigService.has_runtime_endpoint(
                item.provider_id,
                self._effective_provider_family(item),
                self._configured_provider_api_base(item) or None,
            )
            and any(model.enabled for model in self._effective_models(item))
        )

    def _effective_models(self, item: ProviderPanelItem | None) -> tuple[ProviderPanelModelItem, ...]:
        if item is None:
            return ()
        draft = self._drafts.get(item.provider_id)
        effective_ids = (
            item.model_ids
            if draft is None or draft.model_ids is None
            else draft.model_ids
        )
        original_by_id = {
            model.model_id: model
            for model in item.models
        }
        enabled_overrides = {} if draft is None else draft.model_enabled_overrides
        feature_overrides = {} if draft is None else draft.model_feature_overrides
        mode_overrides = {} if draft is None else draft.model_mode_overrides
        models: list[ProviderPanelModelItem] = []
        for model_id in effective_ids:
            base_model = original_by_id.get(model_id, ProviderPanelModelItem(model_id=model_id))
            models.append(
                ProviderPanelModelItem(
                    model_id=model_id,
                    enabled=enabled_overrides.get(model_id, base_model.enabled),
                    features=feature_overrides.get(model_id, base_model.features),
                    model_options=base_model.model_options.model_copy(deep=True),
                    mode=mode_overrides.get(model_id, base_model.mode),
                    max_tokens=base_model.max_tokens,
                    context_window=base_model.context_window,
                )
            )
        for custom_draft in self._custom_model_drafts_for_provider(item.provider_id):
            models.append(
                ProviderPanelModelItem(
                    model_id=custom_draft.model_id.strip(),
                    enabled=custom_draft.enabled,
                    features=custom_draft.features,
                    mode=custom_draft.mode,
                    draft_key=custom_draft.key,
                )
            )
        return tuple(models)

    def _effective_model_ids(self, item: ProviderPanelItem) -> tuple[str, ...]:
        return tuple(model.model_id.strip() for model in self._effective_models(item))

    def _original_model_enabled(self, item: ProviderPanelItem, model_id: str) -> bool:
        for model in item.models:
            if model.model_id == model_id:
                return model.enabled
        return True

    def _original_model_features(
        self,
        item: ProviderPanelItem,
        model_id: str,
    ) -> tuple[ModelFeature, ...] | None:
        for model in item.models:
            if model.model_id == model_id:
                return model.features
        return None

    def _original_model_mode(
        self,
        item: ProviderPanelItem,
        model_id: str,
    ) -> ModelKind | None:
        for model in item.models:
            if model.model_id == model_id:
                return model.mode
        return None

    def _selected_model_entry(self, item: ProviderPanelItem) -> ProviderModelListEntry | None:
        entries = self._visible_model_entries(item)
        if not entries:
            return None
        index = max(0, min(len(entries) - 1, self._selected_model_index))
        return entries[index]

    def _enabled_model_count(self, item: ProviderPanelItem | None) -> int:
        return sum(1 for model in self._effective_models(item) if model.enabled)

    def _status_text(self, item: ProviderPanelItem) -> str:
        if self._is_deleted(item):
            return "deleted"
        return "enabled" if self._effective_enabled(item) else "disabled"

    def _list_entry_style(self, entry: ProviderListEntry) -> str:
        if entry.kind == "custom_provider":
            return themed_style("accent")
        if entry.status == "deleted":
            return themed_style("error")
        if entry.enabled:
            return themed_style("success")
        return themed_style("subtle")

    def _request_repaint(self) -> None:
        try:
            asyncio.get_running_loop().call_soon(self._request_refresh)
        except RuntimeError:
            self._request_refresh()

    def _start_provider_edit(self, item: ProviderPanelItem) -> None:
        self._hide_api_key_reveal()
        self._selected_provider_edit_field_index = 0
        self._view = "provider_edit"
        self._prune_provider_connection(item)
        self._prune_draft(item.provider_id)

    def _open_provider_edit_family_picker(self, item: ProviderPanelItem) -> None:
        self._family_search.reset()
        current_family = self._effective_provider_family(item)
        try:
            self._selected_family_index = CUSTOM_PROVIDER_FAMILIES.index(current_family)
        except ValueError:
            self._selected_family_index = 0
        self._view = "provider_edit_family"

    def _confirm_provider_edit_family(self) -> None:
        item = self.current_item()
        families = self._visible_family_options()
        if item is None or not families:
            return
        family = families[max(0, min(self._selected_family_index, len(families) - 1))]
        connection = self._provider_connection(item, create=True)
        connection.family = family
        self._prune_provider_connection(item)
        self._prune_draft(item.provider_id)
        self._family_search.reset()
        self._view = "provider_edit"
        self._request_repaint()

    def _provider_connection(
        self,
        item: ProviderPanelItem,
        *,
        create: bool,
    ) -> ProviderConnectionDraft:
        draft = self._drafts.get(item.provider_id)
        if draft is not None and draft.provider_connection is not None:
            return draft.provider_connection

        if not create:
            return ProviderConnectionDraft(
                family=item.family,
                api_base=item.api_base or "",
                api_key=item.api_key or "",
                auth_style=item.auth_style or "x_api_key",
            )

        draft = self._draft(item.provider_id)
        connection = ProviderConnectionDraft(
            family=item.family,
            api_base=item.api_base or "",
            api_key=item.api_key or "",
            auth_style=item.auth_style or "auto",
        )
        draft.provider_connection = connection
        return connection

    def _provider_edit_field_value(
        self,
        item: ProviderPanelItem,
        field_name: str,
        focused: bool,
    ) -> str:
        if field_name == "family":
            return self._effective_provider_family(item)
        cursor_pos = self._resolve_cursor_pos_or_none() if focused else None
        if field_name == "api_base":
            return _render_editable_value(self._configured_provider_api_base(item), focused, cursor_pos)
        if field_name == "api_key":
            if self._should_show_provider_edit_api_key_plain(item):
                return _render_editable_value(self._effective_provider_api_key(item), focused, cursor_pos)
            return _render_editable_value(
                _mask_api_key(self._effective_provider_api_key(item)),
                focused,
                cursor_pos,
            )
        if field_name == "auth_style":
            return _auth_style_display(self._effective_auth_style(item))
        if field_name == "enabled":
            return "true" if self._configured_enabled(item) else "false"
        return ""

    def _provider_edit_text_fragments(
        self,
        item: ProviderPanelItem,
        field_name: str,
        base_style: str,
        focused: bool,
    ) -> list[tuple[str, str]] | None:
        cursor_pos = self._resolve_cursor_pos_or_none() if focused else None
        if field_name == "api_base":
            return _render_editable_fragments(
                self._configured_provider_api_base(item),
                focused,
                base_style,
                cursor_pos,
            )
        if field_name == "api_key":
            if self._should_show_provider_edit_api_key_plain(item):
                return _render_editable_fragments(
                    self._effective_provider_api_key(item),
                    focused,
                    base_style,
                    cursor_pos,
                )
            return _render_editable_fragments(
                _mask_api_key(self._effective_provider_api_key(item)),
                focused,
                base_style,
                cursor_pos,
            )
        return None

    def _activate_provider_edit_field(self, item: ProviderPanelItem) -> None:
        visible = self._provider_edit_visible_fields(item)
        field_name = visible[self._selected_provider_edit_field_index]
        if field_name == "family":
            self._open_provider_edit_family_picker(item)
            return
        if field_name == "enabled":
            self._toggle_enabled(item)
            return
        if field_name == "auth_style":
            self._cycle_auth_style(item)

    def _toggle_enabled(self, item: ProviderPanelItem) -> None:
        draft = self._draft(item.provider_id)
        current = self._configured_enabled(item)
        next_value = not current
        draft.enabled = None if next_value == item.enabled else next_value
        self._prune_draft(item.provider_id)
        self._request_repaint()

    def _toggle_deleted(self, item: ProviderPanelItem) -> None:
        draft = self._draft(item.provider_id)
        draft.deleted = not draft.deleted
        self._selected_action_index = 0
        self._prune_draft(item.provider_id)
        self._request_repaint()

    async def _delete_provider(self, item: ProviderPanelItem) -> None:
        await ProviderPanelActions.delete_provider(
            item.provider_id,
            reload_runtime=False,
        )
        self._drafts.pop(item.provider_id, None)
        self._custom_model_drafts = {
            key: draft
            for key, draft in self._custom_model_drafts.items()
            if draft.provider_id != item.provider_id
        }
        if self._editing_custom_model_key is not None:
            draft = self._custom_model_drafts.get(self._editing_custom_model_key)
            if draft is None or draft.provider_id == item.provider_id:
                self._editing_custom_model_key = None
        model_card_manager.reload_from_shared_config()
        self._view = "list"
        self._selected_action_index = 0
        await self.refresh()
        self._request_repaint()

    async def _fetch_models(self, item: ProviderPanelItem) -> None:
        model_ids = await ProviderPanelActions.fetch_model_ids(item.provider_id)
        draft = self._draft(item.provider_id)
        draft.model_ids = None if model_ids == item.model_ids else tuple(model_ids)
        original_ids = set(item.model_ids)
        original_enabled = {
            model.model_id: model.enabled
            for model in item.models
        }
        for model_id in model_ids:
            if model_id in original_ids:
                continue
            draft.model_enabled_overrides.setdefault(model_id, False)
        for model_id, enabled in list(draft.model_enabled_overrides.items()):
            if model_id not in model_ids:
                draft.model_enabled_overrides.pop(model_id, None)
                continue
            if model_id in original_enabled and enabled == original_enabled[model_id]:
                draft.model_enabled_overrides.pop(model_id, None)
        self._prune_model_enabled_overrides(
            item.provider_id,
            tuple(model_ids) if draft.model_ids is not None else item.model_ids,
        )
        self._prune_model_feature_overrides(
            item.provider_id,
            tuple(model_ids) if draft.model_ids is not None else item.model_ids,
        )
        self._prune_model_mode_overrides(
            item.provider_id,
            tuple(model_ids) if draft.model_ids is not None else item.model_ids,
        )
        self._prune_draft(item.provider_id)
        self._request_repaint()

    def _clear_models(self, item: ProviderPanelItem) -> None:
        draft = self._draft(item.provider_id)
        draft.model_ids = None if not item.model_ids else ()
        self._prune_model_enabled_overrides(item.provider_id, ())
        self._prune_model_feature_overrides(item.provider_id, ())
        self._prune_model_mode_overrides(item.provider_id, ())
        self._prune_draft(item.provider_id)
        self._request_repaint()

    def _toggle_model_enabled(
        self,
        item: ProviderPanelItem,
        model: ProviderPanelModelItem,
    ) -> None:
        if model.draft_key is not None:
            custom_draft = self._custom_model_drafts.get(model.draft_key)
            if custom_draft is None:
                return
            custom_draft.enabled = not custom_draft.enabled
            self._request_repaint()
            return
        draft = self._draft(item.provider_id)
        original_enabled = self._original_model_enabled(item, model.model_id)
        next_value = not model.enabled
        if next_value == original_enabled:
            draft.model_enabled_overrides.pop(model.model_id, None)
        else:
            draft.model_enabled_overrides[model.model_id] = next_value
        self._prune_draft(item.provider_id)
        self._restore_model_selection(model.model_id)
        self._request_repaint()

    def _toggle_selected_model_feature(self, item: ProviderPanelItem) -> None:
        model = self.current_model()
        features = self._visible_feature_choices()
        if model is None or not features:
            return
        feature = features[max(0, min(self._selected_feature_index, len(features) - 1))]
        current_features = list(model.features or ())
        if feature in current_features:
            current_features = [item for item in current_features if item != feature]
        else:
            current_features.append(feature)
        normalized_features = tuple(
            choice
            for choice in MODEL_FEATURE_CHOICES
            if choice in current_features
        )
        if model.draft_key is not None:
            custom_draft = self._custom_model_drafts.get(model.draft_key)
            if custom_draft is None:
                return
            custom_draft.features = normalized_features or None
            self._request_repaint()
            return
        original_features = tuple(self._original_model_features(item, model.model_id) or ())
        draft = self._draft(item.provider_id)
        if normalized_features == original_features:
            draft.model_feature_overrides.pop(model.model_id, None)
        else:
            draft.model_feature_overrides[model.model_id] = normalized_features
        self._prune_draft(item.provider_id)
        self._request_repaint()

    def _cycle_model_mode(
        self,
        item: ProviderPanelItem,
        model: ProviderPanelModelItem,
    ) -> None:
        current_mode = self._current_model_mode(item, model)
        if current_mode in MODEL_KIND_CHOICES:
            current_index = MODEL_KIND_CHOICES.index(current_mode)
            next_mode = MODEL_KIND_CHOICES[(current_index + 1) % len(MODEL_KIND_CHOICES)]
        else:
            next_mode = MODEL_KIND_CHOICES[0]
        if model.draft_key is not None:
            custom_draft = self._custom_model_drafts.get(model.draft_key)
            if custom_draft is None:
                return
            custom_draft.mode = next_mode
            self._request_repaint()
            return
        original_mode = self._original_model_mode(item, model.model_id)
        draft = self._draft(item.provider_id)
        if next_mode == original_mode:
            draft.model_mode_overrides.pop(model.model_id, None)
        else:
            draft.model_mode_overrides[model.model_id] = next_mode
        self._prune_draft(item.provider_id)
        self._request_repaint()

    def _prune_model_enabled_overrides(
        self,
        provider_id: str,
        allowed_model_ids: tuple[str, ...],
    ) -> None:
        draft = self._drafts.get(provider_id)
        if draft is None or not draft.model_enabled_overrides:
            return
        allowed = set(allowed_model_ids)
        draft.model_enabled_overrides = {
            model_id: enabled
            for model_id, enabled in draft.model_enabled_overrides.items()
            if model_id in allowed
        }

    def _prune_model_feature_overrides(
        self,
        provider_id: str,
        allowed_model_ids: tuple[str, ...],
    ) -> None:
        draft = self._drafts.get(provider_id)
        if draft is None or not draft.model_feature_overrides:
            return
        allowed = set(allowed_model_ids)
        draft.model_feature_overrides = {
            model_id: features
            for model_id, features in draft.model_feature_overrides.items()
            if model_id in allowed
        }

    def _prune_model_mode_overrides(
        self,
        provider_id: str,
        allowed_model_ids: tuple[str, ...],
    ) -> None:
        draft = self._drafts.get(provider_id)
        if draft is None or not draft.model_mode_overrides:
            return
        allowed = set(allowed_model_ids)
        draft.model_mode_overrides = {
            model_id: mode
            for model_id, mode in draft.model_mode_overrides.items()
            if model_id in allowed
        }

    def _prune_provider_connection(self, item: ProviderPanelItem) -> None:
        draft = self._drafts.get(item.provider_id)
        if draft is None or draft.provider_connection is None:
            return
        if (
            draft.provider_connection.family.strip() == item.family.strip()
            and
            draft.provider_connection.api_base.strip() == (item.api_base or "").strip()
            and draft.provider_connection.api_key.strip() == (item.api_key or "").strip()
            and draft.provider_connection.auth_style == (item.auth_style or "x_api_key")
        ):
            draft.provider_connection = None

    def _build_model_card(
        self,
        item: ProviderPanelItem,
        model: ProviderPanelModelItem,
    ) -> ModelCard:
        return ModelCard(
            id=model.model_id,
            name=model.model_id,
            enabled=model.enabled,
            provider_id=item.provider_id,
            provider_family=self._effective_provider_family(item),
            provider_base_url=self._resolved_provider_api_base(item) or None,
            features=None if model.features is None else list(model.features),
            model_options=model.model_options.model_copy(deep=True),
            mode=model.mode,
            max_tokens=model.max_tokens,
            context_window=model.context_window,
        )

    def _current_model_mode(
        self,
        item: ProviderPanelItem,
        model: ProviderPanelModelItem,
    ) -> ModelKind | None:
        return self._build_model_card(item, model).get_mode()

    def _current_search_state(self) -> PanelSearchState:
        if self._view == "model_features":
            return self._feature_search
        if self._view in {"custom_provider_family", "provider_edit_family"}:
            return self._family_search
        if self._view == "models":
            return self._model_search
        return self._provider_search

    def _all_list_entries(self) -> tuple[ProviderListEntry, ...]:
        entries: list[ProviderListEntry] = [
            ProviderListEntry(
                key=item.key,
                kind="provider",
                provider_id=item.provider_id,
                family=self._effective_provider_family(item),
                enabled=self._effective_enabled(item),
                source_scope=item.source_scope,
                model_count=len(self._effective_models(item)),
                enabled_model_count=self._enabled_model_count(item),
                status=self._status_text(item),
                api_base=self._resolved_provider_api_base(item) or None,
            )
            for item in self._snapshot.items
        ]
        entries.extend(
            ProviderListEntry(
                key=draft.key,
                kind="custom_provider_draft",
                provider_id=draft.provider_id.strip() or "(new provider)",
                family=draft.family,
                enabled=draft.enabled,
                source_scope="user",
                model_count=0,
                enabled_model_count=0,
                status="draft",
                api_base=draft.api_base.strip() or None,
            )
            for draft in self._custom_provider_drafts.values()
        )
        entries.append(
            ProviderListEntry(
                key=CUSTOM_PROVIDER_ROW_KEY,
                kind="custom_provider",
                provider_id="custom provider",
                status="create",
            )
        )
        return tuple(entries)

    def _visible_list_entries(self) -> tuple[ProviderListEntry, ...]:
        return tuple(
            entry
            for entry in self._all_list_entries()
            if self._provider_search.matches(
                entry.provider_id,
                entry.family,
                entry.api_base,
                entry.source_scope,
                entry.status,
                "enabled" if entry.kind == "custom_provider_draft" and entry.enabled else None,
                "disabled" if entry.kind == "custom_provider_draft" and not entry.enabled else None,
                "custom provider" if entry.kind == "custom_provider" else None,
            )
        )

    def _all_model_entries(
        self,
        item: ProviderPanelItem | None,
    ) -> tuple[ProviderModelListEntry, ...]:
        if item is None:
            return ()
        entries: list[ProviderModelListEntry] = [
            ProviderModelListEntry(
                key=model.draft_key or model.model_id,
                kind="model",
                model=model,
            )
            for model in self._effective_models(item)
        ]
        entries.append(
            ProviderModelListEntry(
                key=CUSTOM_MODEL_ROW_KEY,
                kind="custom_model",
                model=None,
            )
        )
        return tuple(entries)

    def _visible_model_entries(
        self,
        item: ProviderPanelItem | None,
    ) -> tuple[ProviderModelListEntry, ...]:
        entries = [
            entry
            for entry in self._all_model_entries(item)
            if (
                self._model_search.matches(
                    self._model_list_entry_label(entry),
                    _model_status_text(entry.model.enabled) if entry.model is not None else None,
                    "enabled" if entry.model is not None and entry.model.enabled else None,
                    "disabled" if entry.model is not None and not entry.model.enabled else None,
                    "draft" if entry.model is not None and entry.model.draft_key is not None else None,
                    "custom model" if entry.kind == "custom_model" else None,
                )
            )
        ]
        entries.sort(
            key=lambda entry: (
                entry.kind == "custom_model",
                not (entry.model.enabled if entry.model is not None else False),
                self._model_list_entry_label(entry).lower(),
            )
        )
        return tuple(entries)

    def _model_list_entry_label(self, entry: ProviderModelListEntry) -> str:
        if entry.kind == "custom_model":
            return "custom model"
        model = entry.model
        if model is None:
            return "(new model)"
        return model.model_id or "(new model)"

    def _custom_model_drafts_for_provider(
        self,
        provider_id: str,
    ) -> tuple[CustomModelDraft, ...]:
        return tuple(
            draft
            for draft in self._custom_model_drafts.values()
            if draft.provider_id == provider_id
        )

    def _visible_feature_choices(self) -> tuple[ModelFeature, ...]:
        return tuple(
            feature
            for feature in MODEL_FEATURE_CHOICES
            if self._feature_search.matches(feature)
        )

    def _visible_family_options(self) -> tuple[str, ...]:
        return tuple(
            family
            for family in CUSTOM_PROVIDER_FAMILIES
            if self._family_search.matches(family)
        )

    def _picker_family_value(self) -> str:
        if self._view == "custom_provider_family":
            draft = self._editing_custom_provider()
            if draft is not None:
                return draft.family
        if self._view == "provider_edit_family":
            item = self.current_item()
            if item is not None:
                return self._effective_provider_family(item)
        return ""

    def _editing_custom_provider(self) -> CustomProviderDraft | None:
        if self._editing_custom_provider_key is None:
            return None
        return self._custom_provider_drafts.get(self._editing_custom_provider_key)

    def _start_custom_provider(self) -> None:
        self._custom_provider_counter += 1
        draft = CustomProviderDraft(key=f"custom_provider:{self._custom_provider_counter}")
        self._custom_provider_drafts[draft.key] = draft
        self._selected_key = draft.key
        self._editing_custom_provider_key = draft.key
        self._selected_custom_field_index = 0
        self._selected_family_index = 0
        self._family_search.reset()
        self._hide_api_key_reveal()
        self._view = "custom_provider"

    def _edit_custom_provider(self, draft_key: str) -> None:
        if draft_key not in self._custom_provider_drafts:
            return
        self._selected_key = draft_key
        self._editing_custom_provider_key = draft_key
        self._selected_custom_field_index = 0
        self._selected_family_index = 0
        self._family_search.reset()
        self._hide_api_key_reveal()
        self._view = "custom_provider"

    def _finish_custom_provider_edit(self) -> None:
        draft = self._editing_custom_provider()
        self._view = "list"
        self._selected_custom_field_index = 0
        if draft is None:
            self._editing_custom_provider_key = None
            self._ensure_selection()
            return
        if draft.has_values:
            self._selected_key = draft.key
        else:
            self._custom_provider_drafts.pop(draft.key, None)
            self._selected_key = None
        self._editing_custom_provider_key = None
        self._ensure_selection()

    def _activate_custom_provider_field(self) -> None:
        draft = self._editing_custom_provider()
        if draft is None:
            return
        field_name = CUSTOM_PROVIDER_FIELDS[self._selected_custom_field_index]
        self._hide_api_key_reveal()
        if field_name == "family":
            self._open_custom_provider_family_picker(draft)
        elif field_name == "enabled":
            draft.enabled = not draft.enabled
        self._request_repaint()

    def _open_custom_provider_family_picker(self, draft: CustomProviderDraft) -> None:
        self._family_search.reset()
        try:
            self._selected_family_index = CUSTOM_PROVIDER_FAMILIES.index(draft.family)
        except ValueError:
            self._selected_family_index = 0
        self._view = "custom_provider_family"

    def _confirm_custom_provider_family(self) -> None:
        draft = self._editing_custom_provider()
        families = self._visible_family_options()
        if draft is None or not families:
            return
        family = families[max(0, min(self._selected_family_index, len(families) - 1))]
        draft.family = family
        self._family_search.reset()
        self._view = "custom_provider"
        self._request_repaint()

    def _editing_custom_model(self) -> CustomModelDraft | None:
        if self._editing_custom_model_key is None:
            return None
        return self._custom_model_drafts.get(self._editing_custom_model_key)

    def _start_custom_model(self, item: ProviderPanelItem) -> None:
        self._custom_model_counter += 1
        draft = CustomModelDraft(
            key=f"{item.provider_id}:custom_model:{self._custom_model_counter}",
            provider_id=item.provider_id,
        )
        self._custom_model_drafts[draft.key] = draft
        self._editing_custom_model_key = draft.key
        self._selected_custom_model_field_index = 0
        self._hide_api_key_reveal()
        self._restore_model_selection_by_entry_key(draft.key)
        self._view = "custom_model"

    def _edit_custom_model(self, model: ProviderPanelModelItem) -> None:
        if model.draft_key is None or model.draft_key not in self._custom_model_drafts:
            return
        self._editing_custom_model_key = model.draft_key
        self._selected_custom_model_field_index = 0
        self._hide_api_key_reveal()
        self._restore_model_selection_by_entry_key(model.draft_key)
        self._view = "custom_model"

    def _finish_custom_model_edit(self) -> None:
        draft = self._editing_custom_model()
        self._view = "models"
        self._selected_custom_model_field_index = 0
        if draft is None:
            self._editing_custom_model_key = None
            self._ensure_selection()
            return
        selected_entry_key = draft.key if draft.has_values else CUSTOM_MODEL_ROW_KEY
        if not draft.has_values:
            self._custom_model_drafts.pop(draft.key, None)
        self._editing_custom_model_key = None
        self._restore_model_selection_by_entry_key(selected_entry_key)
        self._ensure_selection()

    def _activate_custom_model_field(self) -> None:
        item = self.current_item()
        draft = self._editing_custom_model()
        model = self.current_model()
        if item is None or draft is None or model is None:
            return
        field_name = CUSTOM_MODEL_FIELDS[self._selected_custom_model_field_index]
        if field_name == "enabled":
            self._toggle_model_enabled(item, model)
            return
        if field_name == "features":
            self._feature_search.reset()
            self._selected_feature_index = 0
            self._view = "model_features"
            self._ensure_selection()
            return
        if field_name == "mode":
            self._cycle_model_mode(item, model)

    def _custom_model_field_value(
        self,
        draft: CustomModelDraft,
        field_name: str,
        focused: bool,
    ) -> str:
        cursor_pos = self._resolve_cursor_pos_or_none() if focused else None
        if field_name == "model_id":
            return _render_editable_value(draft.model_id, focused, cursor_pos)
        if field_name == "enabled":
            return "true" if draft.enabled else "false"
        if field_name == "features":
            return f"[{', '.join(draft.features or ())}]" if draft.features else "[]"
        if field_name == "mode":
            return draft.mode or "unknown"
        return ""

    def _custom_model_text_fragments(
        self,
        draft: CustomModelDraft,
        field_name: str,
        base_style: str,
        focused: bool,
    ) -> list[tuple[str, str]] | None:
        cursor_pos = self._resolve_cursor_pos_or_none() if focused else None
        if field_name == "model_id":
            return _render_editable_fragments(
                draft.model_id,
                focused,
                base_style,
                cursor_pos,
            )
        return None

    def _custom_field_value(
        self,
        draft: CustomProviderDraft,
        field_name: str,
        focused: bool,
    ) -> str:
        cursor_pos = self._resolve_cursor_pos_or_none() if focused else None
        if field_name == "provider_id":
            return _render_editable_value(draft.provider_id, focused, cursor_pos)
        if field_name == "family":
            return draft.family
        if field_name == "api_base":
            return _render_editable_value(draft.api_base, focused, cursor_pos)
        if field_name == "api_key":
            if self._should_show_custom_provider_api_key_plain(draft):
                return _render_editable_value(draft.api_key, focused, cursor_pos)
            return _render_editable_value(_mask_api_key(draft.api_key), focused, cursor_pos)
        if field_name == "enabled":
            return "true" if draft.enabled else "false"
        return ""

    def _custom_text_fragments(
        self,
        draft: CustomProviderDraft,
        field_name: str,
        base_style: str,
        focused: bool,
    ) -> list[tuple[str, str]] | None:
        cursor_pos = self._resolve_cursor_pos_or_none() if focused else None
        if field_name == "provider_id":
            return _render_editable_fragments(draft.provider_id, focused, base_style, cursor_pos)
        if field_name == "api_base":
            return _render_editable_fragments(draft.api_base, focused, base_style, cursor_pos)
        if field_name == "api_key":
            if self._should_show_custom_provider_api_key_plain(draft):
                return _render_editable_fragments(draft.api_key, focused, base_style, cursor_pos)
            return _render_editable_fragments(
                _mask_api_key(draft.api_key),
                focused,
                base_style,
                cursor_pos,
            )
        return None

    def _is_deleted(self, item: ProviderPanelItem) -> bool:
        draft = self._drafts.get(item.provider_id)
        return bool(draft.deleted) if draft is not None else False

    def _validate_custom_provider_drafts(self) -> None:
        for draft in self._custom_provider_drafts.values():
            if not draft.provider_id.strip() and not draft.has_values:
                continue
            error = self._custom_provider_validation_error(draft)
            if error is not None:
                raise ValueError(error)

    def _validate_custom_model_drafts(self) -> None:
        for draft in self._custom_model_drafts.values():
            if not draft.model_id.strip() and not draft.has_values:
                continue
            error = self._custom_model_validation_error(draft)
            if error is not None:
                raise ValueError(error)

    def _custom_provider_validation_error(
        self,
        draft: CustomProviderDraft,
    ) -> str | None:
        provider_id = draft.provider_id.strip()
        if not provider_id:
            return "Custom provider is incomplete" if draft.has_values else None
        if draft.family not in CUSTOM_PROVIDER_FAMILIES:
            return f'Family "{draft.family}" is not supported by LiteLLM'
        reserved_existing_ids = self._existing_provider_ids(excluding_key=draft.key)
        if provider_id in reserved_existing_ids:
            return f'Provider "{provider_id}" already exists'
        seen_draft_ids = {
            other.provider_id.strip()
            for other in self._custom_provider_drafts.values()
            if other.key != draft.key and other.provider_id.strip()
        }
        if provider_id in seen_draft_ids:
            return f'Provider "{provider_id}" already exists'
        return None

    def _existing_provider_ids(self, *, excluding_key: str | None = None) -> set[str]:
        existing = {
            item.provider_id
            for item in self._snapshot.items
            if not self._is_deleted(item)
        }
        for draft in self._custom_provider_drafts.values():
            if draft.key == excluding_key:
                continue
            provider_id = draft.provider_id.strip()
            if provider_id:
                existing.add(provider_id)
        return existing

    def _custom_model_validation_error(
        self,
        draft: CustomModelDraft,
    ) -> str | None:
        model_id = draft.model_id.strip()
        if not model_id:
            return "Custom model is incomplete" if draft.has_values else None
        item = next(
            (candidate for candidate in self._snapshot.items if candidate.provider_id == draft.provider_id),
            None,
        )
        if item is None:
            return "Provider is no longer available"
        existing_ids = self._existing_model_ids(item, excluding_key=draft.key)
        if model_id in existing_ids:
            return f'Model "{model_id}" already exists'
        return None

    def _existing_model_ids(
        self,
        item: ProviderPanelItem,
        *,
        excluding_key: str | None = None,
    ) -> set[str]:
        return {
            model.model_id.strip()
            for model in self._effective_models(item)
            if model.model_id.strip() and model.draft_key != excluding_key
        }

    def _can_reveal_api_key(self) -> bool:
        item = self.current_item()
        if self._view == "provider_edit" and item is not None:
            visible = self._provider_edit_visible_fields(item)
            return visible[self._selected_provider_edit_field_index] == "api_key"
        draft = self._editing_custom_provider()
        return draft is not None and CUSTOM_PROVIDER_FIELDS[self._selected_custom_field_index] == "api_key"

    def _should_show_provider_edit_api_key_plain(self, item: ProviderPanelItem) -> bool:
        if self._api_key_visibility_override is not None:
            return self._api_key_visibility_override
        return not bool(item.api_key or "")

    def _should_show_custom_provider_api_key_plain(self, draft: CustomProviderDraft) -> bool:
        if self._api_key_visibility_override is not None:
            return self._api_key_visibility_override
        return True

    def _hide_api_key_reveal(self) -> None:
        self._api_key_visibility_override = None

    def _is_api_key_revealed(self) -> bool:
        return self._is_api_key_visible()

    def _is_api_key_visible(self) -> bool:
        if self._view == "provider_edit":
            item = self.current_item()
            if item is None:
                return False
            return self._should_show_provider_edit_api_key_plain(item)
        draft = self._editing_custom_provider()
        if draft is None:
            return False
        return self._should_show_custom_provider_api_key_plain(draft)


async def build_provider_snapshot() -> ProviderPanelSnapshot:
    try:
        summary = await asyncio.to_thread(
            lambda: ProviderConfigService.summary(scope="user")
        )
    except Exception as exc:
        return ProviderPanelSnapshot(error=f"{type(exc).__name__}: {exc}")
    items = tuple(
        ProviderPanelItem(
            key=item.provider_id,
            provider_id=item.provider_id,
            enabled=item.enabled,
            source_scope=item.source_scope,
            family=item.family,
            api_base=item.api_base,
            resolved_api_base=item.resolved_api_base,
            models=tuple(
                ProviderPanelModelItem(
                    model_id=model.model_id,
                    enabled=model.enabled,
                    features=model.features,
                    model_options=model.model_options.model_copy(deep=True),
                    mode=model.mode,
                    max_tokens=model.max_tokens,
                    context_window=model.context_window,
                )
                for model in item.models
            ),
            api_key=item.api_key,
            auth_style=item.auth_style,
        )
        for item in summary
    )
    return ProviderPanelSnapshot(items=items)


def _format_optional_int(value: int | None) -> str:
    if value is None:
        return "unknown"
    return str(value)


def _format_optional_count(values: dict[str, str]) -> str:
    count = len(values)
    if count == 0:
        return "none"
    return str(count)


def _format_csv(values: tuple[str, ...] | list[str] | None, *, fallback: str) -> str:
    if not values:
        return fallback
    return ", ".join(values)


def _custom_field_label(field_name: str) -> str:
    labels = {
        "provider_id": "Provider ID",
        "model_id": "Model ID",
        "family": "Family",
        "api_base": "Base URL",
        "api_key": "API Key",
        "auth_style": "Auth Style",
        "enabled": "Enabled",
        "features": "Features",
        "mode": "Mode",
    }
    return labels.get(field_name, field_name)


def _mask_api_key(value: str) -> str:
    if not value:
        return ""
    return "*" * len(value)


def _render_editable_value(value: str, focused: bool, cursor_pos: int | None = None) -> str:
    content = value or "_"
    if not focused:
        return content
    if cursor_pos is None or cursor_pos >= len(value):
        return f"{value}_"
    return value


def _auth_style_display(value: str) -> str:
    display_map = {
        "x_api_key": "x-api-key",
        "bearer": "bearer",
    }
    return display_map.get(value, value)


def _cursor_style() -> str:
    return "fg:#000000 bg:#ffffff nounderline"


def _render_editable_fragments(
    value: str,
    focused: bool,
    base_style: str,
    cursor_pos: int | None = None,
) -> list[tuple[str, str]]:
    if not focused:
        return [(base_style, value or "_")]
    cursor_style = _cursor_style()
    if not value:
        return [(cursor_style, " ")]
    pos = len(value) if cursor_pos is None else max(0, min(cursor_pos, len(value)))
    if pos >= len(value):
        return [(base_style, value), (cursor_style, " ")]
    return [
        (base_style, value[:pos]),
        (cursor_style, value[pos]),
        (base_style, value[pos + 1 :]),
    ]


def _normalize_panel_pasted_text(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "")


def _compose_panel(
    *,
    width: int,
    height: int,
    input_frame: InputFrameRenderer,
    lines: list[PromptLocalPanelLine],
    hint: str,
    focus_line: int | None = None,
    pinned_top_line_count: int = 0,
    hidden_above: bool = False,
    hidden_below: bool = False,
) -> FormattedText:
    return PromptLocalPanelFormatter.compose(
        spec=PromptLocalPanelSpec(
            width=width,
            height=height,
            lines=lines,
            hint=hint,
            focus_line=focus_line,
            pinned_top_line_count=pinned_top_line_count,
            hidden_above=hidden_above,
            hidden_below=hidden_below,
        ),
        input_frame=input_frame,
    )


def _formatted_text_line_count(value: FormattedText) -> int:
    text = "".join(fragment[1] for fragment in value)
    if not text:
        return 0
    return len(text.splitlines())

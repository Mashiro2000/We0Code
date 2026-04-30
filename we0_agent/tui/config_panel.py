from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal

from prompt_toolkit.formatted_text import FormattedText

from we0_agent.common.settings.models import ModelRef, ProjectSettings
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.core.session.thinking_state import set_thinking_enabled
from we0_agent.tui.layout import InputFrameRenderer
from we0_agent.tui.panel_search import (
    SEARCH_BOX_LINE_COUNT,
    PanelSearchRenderer,
    PanelSearchState,
)
from we0_agent.tui.theme_tokens import style as themed_style
from we0_agent.tui.viewport_lines import FixedWindowViewport
from we0_agent.tui.prompt_local_panel import (
    PromptLocalInputFrameRenderer,
    PromptLocalPanelLine,
    PromptLocalPanelFormatter,
    PromptLocalPanelSpec,
)

ConfigView = Literal["list", "language", "model"]
ConfigItemKind = Literal["bool", "language", "model", "model_tier"]


@dataclass(slots=True)
class ConfigPanelController:
    _open: bool = False

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False

    @property
    def is_open(self) -> bool:
        return self._open


@dataclass(slots=True, frozen=True)
class ConfigItem:
    key: str
    label: str
    kind: ConfigItemKind
    value_text: str
    bool_value: bool | None = None
    tier_name: str | None = None


@dataclass(slots=True)
class ConfigDraft:
    auto_compact: bool | None = None
    thinking_mode: bool | None = None
    prompt_suggestions: bool | None = None
    mouse_tracking: bool | None = None
    language: str | None = None
    auto_memory_enabled: bool | None = None
    auto_dream: bool | None = None
    model_provider: str | None = None
    model_id: str | None = None
    tier_fast_provider: str | None = None
    tier_fast_model: str | None = None
    tier_pro_provider: str | None = None
    tier_pro_model: str | None = None
    tier_max_provider: str | None = None
    tier_max_model: str | None = None

    @property
    def has_changes(self) -> bool:
        return any(
            getattr(self, f.name) is not None
            for f in self.__dataclass_fields__.values()
        )


def _model_label(ref: ModelRef | None) -> str:
    if ref is None:
        return "(not set)"
    return f"{ref.provider}/{ref.model}"


def _tier_label(ref: ModelRef | None) -> str:
    if ref is None:
        return "(inherit)"
    return f"{ref.provider}/{ref.model}"


def build_config_items(draft: ConfigDraft) -> tuple[ConfigItem, ...]:
    settings = SettingsStore.current()
    auto_compact = draft.auto_compact if draft.auto_compact is not None else settings.code.runtime.compaction.auto
    thinking = draft.thinking_mode if draft.thinking_mode is not None else settings.common.chat.reasoning.enabled
    suggestions = draft.prompt_suggestions if draft.prompt_suggestions is not None else settings.code.runtime.prompt_suggestions
    mouse_tracking = draft.mouse_tracking if draft.mouse_tracking is not None else settings.code.runtime.mouse_tracking
    language = draft.language if draft.language is not None else settings.common.language
    auto_memory_enabled = (
        draft.auto_memory_enabled
        if draft.auto_memory_enabled is not None
        else settings.code.memory.enabled
    )
    auto_dream = (
        draft.auto_dream
        if draft.auto_dream is not None
        else settings.code.memory.auto_dream
    )

    if draft.model_provider is not None and draft.model_id is not None:
        model_text = f"{draft.model_provider}/{draft.model_id}"
    else:
        model_text = _model_label(settings.common.chat.default)

    tier_fast = settings.common.chat.tiers.fast
    if draft.tier_fast_provider is not None and draft.tier_fast_model is not None:
        tier_fast = ModelRef(provider=draft.tier_fast_provider, model=draft.tier_fast_model)
    tier_pro = settings.common.chat.tiers.pro
    if draft.tier_pro_provider is not None and draft.tier_pro_model is not None:
        tier_pro = ModelRef(provider=draft.tier_pro_provider, model=draft.tier_pro_model)
    tier_max = settings.common.chat.tiers.max
    if draft.tier_max_provider is not None and draft.tier_max_model is not None:
        tier_max = ModelRef(provider=draft.tier_max_provider, model=draft.tier_max_model)

    return (
        ConfigItem(key="auto_compact", label="Auto-compact", kind="bool",
                   value_text="true" if auto_compact else "false", bool_value=auto_compact),
        ConfigItem(key="thinking_mode", label="Thinking mode", kind="bool",
                   value_text="true" if thinking else "false", bool_value=thinking),
        ConfigItem(key="prompt_suggestions", label="Prompt suggestions", kind="bool",
                   value_text="true" if suggestions else "false", bool_value=suggestions),
        ConfigItem(key="mouse_tracking", label="Mouse tracking", kind="bool",
                   value_text="true" if mouse_tracking else "false", bool_value=mouse_tracking),
        ConfigItem(key="language", label="Language", kind="language",
                   value_text=language or "English"),
        ConfigItem(key="auto_memory_enabled", label="Auto-memory", kind="bool",
                   value_text="true" if auto_memory_enabled else "false", bool_value=auto_memory_enabled),
        ConfigItem(key="auto_dream", label="Auto-dream", kind="bool",
                   value_text="true" if auto_dream else "false", bool_value=auto_dream),
        ConfigItem(key="model", label="Model", kind="model",
                   value_text=model_text),
        ConfigItem(key="tier_fast", label="Tier: fast", kind="model_tier",
                   value_text=_tier_label(tier_fast), tier_name="fast"),
        ConfigItem(key="tier_pro", label="Tier: pro", kind="model_tier",
                   value_text=_tier_label(tier_pro), tier_name="pro"),
        ConfigItem(key="tier_max", label="Tier: max", kind="model_tier",
                   value_text=_tier_label(tier_max), tier_name="max"),
    )


@dataclass(frozen=True, slots=True)
class ModelChoice:
    provider_id: str
    model_id: str

    @property
    def label(self) -> str:
        return f"{self.provider_id}/{self.model_id}"


def collect_model_choices() -> list[ModelChoice]:
    mgr = model_card_manager
    mgr.reload_from_shared_config()
    return [
        ModelChoice(provider_id=m.provider_id or "", model_id=m.id)
        for m in mgr.get_all_models(kind="chat")
        if m.provider_id
    ]


class ConfigPanel:
    def __init__(
            self,
            controller: ConfigPanelController,
            *,
            notify: Callable[[str], None],
            apply_runtime_preferences: Callable[[ProjectSettings], None] | None = None,
            input_frame: InputFrameRenderer | None = None,
    ) -> None:
        self._controller = controller
        self._notify = notify
        self._apply_runtime_preferences = apply_runtime_preferences
        self._input_frame = input_frame or PromptLocalInputFrameRenderer()
        self._draft = ConfigDraft()
        self._items: tuple[ConfigItem, ...] = ()
        self._list_search = PanelSearchState()
        self._model_search = PanelSearchState()
        self._selected_index: int = 0
        self._view: ConfigView = "list"
        # model selector state
        self._model_choices: list[ModelChoice] = []
        self._model_focus: int = 0
        self._model_window_start: int = 0
        self._model_target: str = ""  # "model" | "tier_fast" | "tier_pro" | "tier_max"
        # language editor state
        self._language_buffer: str = ""
        self._render_cache_key: tuple[object, ...] | None = None
        self._render_cache_value = FormattedText([])
        self._render_cache_line_count = 0

    @property
    def is_open(self) -> bool:
        return self._controller.is_open

    @property
    def in_detail(self) -> bool:
        return self._view in {"language", "model"}

    @property
    def view(self) -> ConfigView:
        return self._view

    @property
    def is_searchable(self) -> bool:
        return self._view in {"list", "model"}

    @property
    def is_search_active(self) -> bool:
        return self._current_search_state().active if self.is_searchable else False

    @property
    def search_query(self) -> str:
        return self._current_search_state().query if self.is_searchable else ""

    def open(self) -> None:
        self._controller.open()
        self._draft = ConfigDraft()
        self._list_search.reset()
        self._model_search.reset()
        self._view = "list"
        self._items = build_config_items(self._draft)
        self._selected_index = min(self._selected_index, max(len(self._items) - 1, 0))
        self._model_window_start = 0

    def close(self) -> None:
        self._controller.close()
        self._view = "list"
        self._draft = ConfigDraft()
        self._list_search.reset()
        self._model_search.reset()
        self._model_window_start = 0

    def refresh(self) -> None:
        self._items = build_config_items(self._draft)

    def _dirty_suffix(self) -> str:
        return " *" if self._draft.has_changes else ""

    def move(self, delta: int) -> None:
        if self._view == "list":
            items = self._visible_items()
            if not items:
                return
            self._selected_index = max(0, min(len(items) - 1, self._selected_index + delta))
            return
        if self._view == "model":
            choices = self._visible_model_choices()
            if not choices:
                return
            self._model_focus = max(0, min(len(choices) - 1, self._model_focus + delta))
            self._model_window_start = FixedWindowViewport.next_start(
                total_items=len(choices),
                focus_index=self._model_focus,
                current_start=self._model_window_start,
                max_visible=10,
            )

    def current_item(self) -> ConfigItem | None:
        items = self._visible_items()
        if not items:
            return None
        return items[max(0, min(self._selected_index, len(items) - 1))]

    def start_search(self) -> None:
        if not self.is_searchable:
            return
        self._current_search_state().activate()
        self._ensure_search_selection()

    def accept_search_selection(self) -> None:
        if not self.is_searchable:
            return
        self._current_search_state().deactivate()
        self._ensure_search_selection()

    def clear_search(self) -> bool:
        if not self.is_searchable:
            return False
        search = self._current_search_state()
        if search.has_query:
            search.clear()
            self._ensure_search_selection()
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
        self._ensure_search_selection()

    def search_backspace(self) -> None:
        if not self.is_searchable:
            return
        search = self._current_search_state()
        if search.query:
            search.backspace()
            self._ensure_search_selection()
            return
        search.deactivate()

    def set_search_query(self, query: str) -> None:
        if not self.is_searchable:
            return
        self._current_search_state().query = query
        self._ensure_search_selection()

    def resume_search_backspace(self) -> bool:
        if not self.is_searchable:
            return False
        search = self._current_search_state()
        if search.active or not search.has_query:
            return False
        search.activate()
        search.backspace()
        self._ensure_search_selection()
        return True

    def toggle_bool(self) -> None:
        """Space key: toggle current bool item."""
        item = self.current_item()
        if item is None or item.kind != "bool":
            return
        current = item.bool_value or False
        new_value = not current
        if item.key == "auto_compact":
            self._draft.auto_compact = new_value
        elif item.key == "thinking_mode":
            self._draft.thinking_mode = new_value
        elif item.key == "prompt_suggestions":
            self._draft.prompt_suggestions = new_value
        elif item.key == "mouse_tracking":
            self._draft.mouse_tracking = new_value
        elif item.key == "auto_memory_enabled":
            self._draft.auto_memory_enabled = new_value
        elif item.key == "auto_dream":
            self._draft.auto_dream = new_value
        self._items = build_config_items(self._draft)

    def activate(self) -> None:
        """Enter key in list view: open detail for non-bool items, or save all."""
        item = self.current_item()
        if item is None:
            return
        if item.kind == "bool":
            self.toggle_bool()
            return
        if item.kind == "language":
            self._view = "language"
            self._language_buffer = item.value_text if item.value_text != "English" else ""
            return
        if item.kind in ("model", "model_tier"):
            self._model_target = item.key
            self._model_choices = collect_model_choices()
            self._model_search.reset()
            self._model_focus = self._find_current_model_index(item)
            self._view = "model"
            return

    def save(self, *, close_after_save: bool = True) -> str:
        """Persist draft to settings file."""
        if not self._draft.has_changes:
            if close_after_save:
                self.close()
            return "No changes"
        mouse_tracking_changed = self._draft.mouse_tracking is not None
        settings = SettingsStore.current()
        if self._draft.auto_compact is not None:
            settings.code.runtime.compaction.auto = self._draft.auto_compact
        if self._draft.thinking_mode is not None:
            settings.common.chat.reasoning.enabled = self._draft.thinking_mode
        if self._draft.prompt_suggestions is not None:
            settings.code.runtime.prompt_suggestions = self._draft.prompt_suggestions
        if self._draft.mouse_tracking is not None:
            settings.code.runtime.mouse_tracking = self._draft.mouse_tracking
        if self._draft.language is not None:
            settings.common.language = self._draft.language
        if self._draft.auto_memory_enabled is not None:
            settings.code.memory.enabled = self._draft.auto_memory_enabled
        if self._draft.auto_dream is not None:
            settings.code.memory.auto_dream = self._draft.auto_dream
        if self._draft.model_provider is not None and self._draft.model_id is not None:
            settings.common.chat.default = ModelRef(provider=self._draft.model_provider, model=self._draft.model_id)
        if self._draft.tier_fast_provider is not None and self._draft.tier_fast_model is not None:
            settings.common.chat.tiers.fast = ModelRef(provider=self._draft.tier_fast_provider, model=self._draft.tier_fast_model)
        if self._draft.tier_pro_provider is not None and self._draft.tier_pro_model is not None:
            settings.common.chat.tiers.pro = ModelRef(provider=self._draft.tier_pro_provider, model=self._draft.tier_pro_model)
        if self._draft.tier_max_provider is not None and self._draft.tier_max_model is not None:
            settings.common.chat.tiers.max = ModelRef(provider=self._draft.tier_max_provider, model=self._draft.tier_max_model)
        SettingsStore.save(settings)
        if self._draft.thinking_mode is not None:
            set_thinking_enabled(
                self._draft.thinking_mode,
                project_root=settings.project_root,
                persist=False,
            )
        if self._apply_runtime_preferences is not None:
            self._apply_runtime_preferences(settings)
        self._draft = ConfigDraft()
        self.refresh()
        if close_after_save:
            self.close()
        if mouse_tracking_changed:
            return "Config saved (restart TUI to apply mouse tracking change)"
        return "Config saved"

    def go_back(self) -> None:
        if self._view in {"language", "model"}:
            if self._view == "model":
                self._model_search.reset()
            self._view = "list"
            return
        self.close()

    # ---- Language editor ----

    def language_input(self, char: str) -> None:
        self._language_buffer += char

    def language_backspace(self) -> None:
        self._language_buffer = self._language_buffer[:-1]

    def language_confirm(self) -> None:
        value = self._language_buffer.strip() or "English"
        self._draft.language = value
        self._items = build_config_items(self._draft)
        self._view = "list"

    # ---- Model selector ----

    def model_confirm(self) -> None:
        choices = self._visible_model_choices()
        if not choices:
            return
        choice = choices[self._model_focus]
        target = self._model_target
        if target == "model":
            self._draft.model_provider = choice.provider_id
            self._draft.model_id = choice.model_id
        elif target == "tier_fast":
            self._draft.tier_fast_provider = choice.provider_id
            self._draft.tier_fast_model = choice.model_id
        elif target == "tier_pro":
            self._draft.tier_pro_provider = choice.provider_id
            self._draft.tier_pro_model = choice.model_id
        elif target == "tier_max":
            self._draft.tier_max_provider = choice.provider_id
            self._draft.tier_max_model = choice.model_id
        self._items = build_config_items(self._draft)
        self._view = "list"

    # ---- Rendering ----

    def render(self, *, width: int, height: int, toast_text: str = "") -> FormattedText:
        cached = self._cached_render(width=width, height=height, toast_text=toast_text)
        if cached is not None:
            return cached
        if self._view == "language":
            rendered = self._render_language(width=width, height=height, toast_text=toast_text)
            self._store_render_cache(width=width, height=height, toast_text=toast_text, rendered=rendered)
            return rendered
        if self._view == "model":
            rendered = self._render_model(width=width, height=height, toast_text=toast_text)
            self._store_render_cache(width=width, height=height, toast_text=toast_text, rendered=rendered)
            return rendered
        rendered = self._render_list(width=width, height=height, toast_text=toast_text)
        self._store_render_cache(width=width, height=height, toast_text=toast_text, rendered=rendered)
        return rendered

    def preferred_height(self, *, width: int, max_height: int, toast_text: str = "") -> int:
        rendered = self.render(width=width, height=max_height, toast_text=toast_text)
        measured = self._render_cache_line_count or _formatted_text_line_count(rendered)
        return max(1, min(measured, max_height))

    def _render_list(self, *, width: int, height: int, toast_text: str) -> FormattedText:
        lines: list[PromptLocalPanelLine] = []
        focus_line: int | None = None
        if toast_text:
            lines.append((themed_style("subtle"), toast_text))
            lines.append(("", ""))
        PanelSearchRenderer.append_search_box(
            lines,
            width=width,
            state=self._list_search,
            placeholder="settings",
        )

        lines.append((themed_style("text", bold=True), f"  Config{self._dirty_suffix()}"))
        lines.append(("", ""))

        value_col = min(max(width // 2 + 6, 28), max(width - 20, 20))
        visible_items = self._visible_items()
        for idx, item in enumerate(visible_items):
            focused = idx == self._selected_index
            prefix = "❯ " if focused else "  "
            style = themed_style("accent", bold=True) if focused else themed_style("inactive")
            label_part = f"  {prefix}{item.label}"
            padding = max(value_col - len(label_part), 2)
            line_text = f"{label_part}{' ' * padding}{item.value_text}"
            lines.append((style, _truncate(line_text, width)))
            if focused:
                focus_line = len(lines) - 1
        if not visible_items:
            lines.append((themed_style("subtle"), "  No matching settings"))

        hint = "Enter/Tab to change · / to search · Ctrl-S to save · Esc to cancel"
        if self._draft.has_changes:
            hint = "Enter/Tab to change · / to search · Ctrl-S to save · Esc to discard"
        return _compose_panel(
            width=width,
            height=height,
            input_frame=self._input_frame,
            lines=lines,
            hint=hint,
            focus_line=focus_line,
            pinned_top_line_count=SEARCH_BOX_LINE_COUNT,
        )

    def _render_language(self, *, width: int, height: int, toast_text: str) -> FormattedText:
        lines: list[PromptLocalPanelLine] = []
        if toast_text:
            lines.append((themed_style("subtle"), toast_text))
            lines.append(("", ""))
        lines.append((themed_style("text", bold=True), f"  Language{self._dirty_suffix()}"))
        lines.append(("", ""))
        lines.append((themed_style("inactive"), "  Enter your preferred response and voice language:"))
        lines.append(("", ""))
        cursor_text = self._language_buffer + "_"
        lines.append((themed_style("accent", bold=True), f"  > {cursor_text}"))
        lines.append(("", ""))
        lines.append((themed_style("subtle"), '  Leave empty for default (English)'))
        return _compose_panel(
            width=width,
            height=height,
            input_frame=self._input_frame,
            lines=lines,
            hint="Enter to confirm · Esc to cancel",
        )

    def _render_model(self, *, width: int, height: int, toast_text: str) -> FormattedText:
        lines: list[PromptLocalPanelLine] = []
        focus_line: int | None = None
        if toast_text:
            lines.append((themed_style("subtle"), toast_text))
            lines.append(("", ""))
        title = "Model" if self._model_target == "model" else f"Tier: {self._model_target.replace('tier_', '')}"
        PanelSearchRenderer.append_search_box(
            lines,
            width=width,
            state=self._model_search,
            placeholder="models",
        )
        choices = self._visible_model_choices()
        has_above = False
        has_below = False
        first_item_line_index: int | None = None
        lines.append((themed_style("text", bold=True), f"  Choose {title}{self._dirty_suffix()}"))
        lines.append((themed_style("inactive"), f"  {len(choices)} shown"))

        if not self._model_choices:
            lines.append(("", ""))
            lines.append((themed_style("subtle"), "  No enabled models available"))
        elif not choices:
            lines.append(("", ""))
            lines.append((themed_style("subtle"), "  No matching models"))
        else:
            # determine current model for marker
            current_label = self._current_model_label()
            number_width = len(str(len(choices)))
            windowed_choices, _window_start, has_above, has_below = FixedWindowViewport.slice_items(
                choices,
                focus_index=self._model_focus,
                current_start=self._model_window_start,
                max_visible=10,
            )
            for idx, choice in windowed_choices:
                if first_item_line_index is None:
                    first_item_line_index = len(lines)
                focused = idx == self._model_focus
                is_current = choice.label == current_label
                prefix_style = themed_style("accent", bold=True) if focused else themed_style("inactive")
                number_style = themed_style("accent", bold=True) if focused else themed_style("inactive")
                label_style = (
                    themed_style("accent", bold=True)
                    if focused
                    else (themed_style("success") if is_current else themed_style("text"))
                )
                lines.append(
                    [
                        ("", "  "),
                        (prefix_style, "❯ " if focused else "  "),
                        (number_style, f"{idx + 1:>{number_width}}. "),
                        (label_style, choice.label),
                    ]
                )
                if focused:
                    focus_line = len(lines) - 1

        return _compose_panel(
            width=width,
            height=height,
            input_frame=self._input_frame,
            lines=lines,
            hint="↑↓ to navigate · Enter to confirm · / to search · Esc to cancel",
            focus_line=focus_line,
            hidden_above=has_above if choices else False,
            hidden_below=has_below if choices else False,
            pinned_top_line_count=first_item_line_index if first_item_line_index is not None else SEARCH_BOX_LINE_COUNT,
        )

    def _find_current_model_index(self, item: ConfigItem) -> int:
        current_label = item.value_text
        for idx, choice in enumerate(self._model_choices):
            if choice.label == current_label:
                return idx
        return 0

    def _current_model_label(self) -> str:
        settings = SettingsStore.current()
        target = self._model_target
        if target == "model":
            ref = settings.common.chat.default
        elif target == "tier_fast":
            ref = settings.common.chat.tiers.fast
        elif target == "tier_pro":
            ref = settings.common.chat.tiers.pro
        elif target == "tier_max":
            ref = settings.common.chat.tiers.max
        else:
            return ""
        if ref is None:
            return ""
        return f"{ref.provider}/{ref.model}"

    def _visible_items(self) -> tuple[ConfigItem, ...]:
        return tuple(
            item
            for item in self._items
            if self._list_search.matches(item.label, item.value_text, item.key, item.kind)
        )

    def _visible_model_choices(self) -> list[ModelChoice]:
        return [
            choice
            for choice in self._model_choices
            if self._model_search.matches(choice.provider_id, choice.model_id, choice.label)
        ]

    def _current_search_state(self) -> PanelSearchState:
        if self._view == "model":
            return self._model_search
        return self._list_search

    def _render_state_key(self, *, width: int, height: int, toast_text: str) -> tuple[object, ...]:
        draft = self._draft
        return (
            width,
            height,
            toast_text,
            self._view,
            self._selected_index,
            self._model_focus,
            self._model_window_start,
            self._model_target,
            self._language_buffer,
            self._list_search.query,
            self._list_search.active,
            self._model_search.query,
            self._model_search.active,
            self._items,
            tuple(self._model_choices),
            draft.auto_compact,
            draft.thinking_mode,
            draft.prompt_suggestions,
            draft.mouse_tracking,
            draft.language,
            draft.auto_memory_enabled,
            draft.auto_dream,
            draft.model_provider,
            draft.model_id,
            draft.tier_fast_provider,
            draft.tier_fast_model,
            draft.tier_pro_provider,
            draft.tier_pro_model,
            draft.tier_max_provider,
            draft.tier_max_model,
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

    def _ensure_search_selection(self) -> None:
        if self._view == "list":
            items = self._visible_items()
            if not items:
                self._selected_index = 0
                return
            self._selected_index = min(self._selected_index, len(items) - 1)
            return
        if self._view == "model":
            choices = self._visible_model_choices()
            if not choices:
                self._model_focus = 0
                self._model_window_start = 0
                return
            self._model_focus = min(self._model_focus, len(choices) - 1)
            self._model_window_start = FixedWindowViewport.next_start(
                total_items=len(choices),
                focus_index=self._model_focus,
                current_start=self._model_window_start,
                max_visible=10,
            )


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


def _truncate(text: str, width: int) -> str:
    limit = max(width, 1)
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:1]
    return text[: limit - 1] + "…"


def _formatted_text_line_count(value: FormattedText) -> int:
    text = "".join(fragment[1] for fragment in value)
    if not text:
        return 0
    return len(text.splitlines())

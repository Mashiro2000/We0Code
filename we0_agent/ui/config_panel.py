from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal

from prompt_toolkit.formatted_text import FormattedText

from we0_agent.common.settings.models import ModelRef
from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.provider.model_provider import model_card_manager
from we0_agent.ui.layout import InputFrameRenderer
from we0_agent.ui.panel_search import (
    SEARCH_BOX_LINE_COUNT,
    PanelSearchRenderer,
    PanelSearchState,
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
    language: str | None = None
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
    auto_compact = draft.auto_compact if draft.auto_compact is not None else settings.runtime.compaction.auto
    thinking = draft.thinking_mode if draft.thinking_mode is not None else settings.chat.reasoning.enabled
    suggestions = draft.prompt_suggestions if draft.prompt_suggestions is not None else settings.runtime.prompt_suggestions
    language = draft.language if draft.language is not None else settings.setting.language

    if draft.model_provider is not None and draft.model_id is not None:
        model_text = f"{draft.model_provider}/{draft.model_id}"
    else:
        model_text = _model_label(settings.chat.default)

    tier_fast = settings.chat.tiers.fast
    if draft.tier_fast_provider is not None and draft.tier_fast_model is not None:
        tier_fast = ModelRef(provider=draft.tier_fast_provider, model=draft.tier_fast_model)
    tier_pro = settings.chat.tiers.pro
    if draft.tier_pro_provider is not None and draft.tier_pro_model is not None:
        tier_pro = ModelRef(provider=draft.tier_pro_provider, model=draft.tier_pro_model)
    tier_max = settings.chat.tiers.max
    if draft.tier_max_provider is not None and draft.tier_max_model is not None:
        tier_max = ModelRef(provider=draft.tier_max_provider, model=draft.tier_max_model)

    return (
        ConfigItem(key="auto_compact", label="Auto-compact", kind="bool",
                   value_text="true" if auto_compact else "false", bool_value=auto_compact),
        ConfigItem(key="thinking_mode", label="Thinking mode", kind="bool",
                   value_text="true" if thinking else "false", bool_value=thinking),
        ConfigItem(key="prompt_suggestions", label="Prompt suggestions", kind="bool",
                   value_text="true" if suggestions else "false", bool_value=suggestions),
        ConfigItem(key="language", label="Language", kind="language",
                   value_text=language or "English"),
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
            input_frame: InputFrameRenderer | None = None,
    ) -> None:
        self._controller = controller
        self._notify = notify
        self._input_frame = input_frame or InputFrameRenderer()
        self._draft = ConfigDraft()
        self._items: tuple[ConfigItem, ...] = ()
        self._list_search = PanelSearchState()
        self._model_search = PanelSearchState()
        self._selected_index: int = 0
        self._view: ConfigView = "list"
        # model selector state
        self._model_choices: list[ModelChoice] = []
        self._model_focus: int = 0
        self._model_target: str = ""  # "model" | "tier_fast" | "tier_pro" | "tier_max"
        # language editor state
        self._language_buffer: str = ""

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

    def open(self) -> None:
        self._controller.open()
        self._draft = ConfigDraft()
        self._list_search.reset()
        self._model_search.reset()
        self._view = "list"
        self._items = build_config_items(self._draft)
        self._selected_index = min(self._selected_index, max(len(self._items) - 1, 0))

    def close(self) -> None:
        self._controller.close()
        self._view = "list"
        self._draft = ConfigDraft()
        self._list_search.reset()
        self._model_search.reset()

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
        settings = SettingsStore.current()
        if self._draft.auto_compact is not None:
            settings.runtime.compaction.auto = self._draft.auto_compact
        if self._draft.thinking_mode is not None:
            settings.chat.reasoning.enabled = self._draft.thinking_mode
        if self._draft.prompt_suggestions is not None:
            settings.runtime.prompt_suggestions = self._draft.prompt_suggestions
        if self._draft.language is not None:
            settings.setting.language = self._draft.language
        if self._draft.model_provider is not None and self._draft.model_id is not None:
            settings.chat.default = ModelRef(provider=self._draft.model_provider, model=self._draft.model_id)
        if self._draft.tier_fast_provider is not None and self._draft.tier_fast_model is not None:
            settings.chat.tiers.fast = ModelRef(provider=self._draft.tier_fast_provider, model=self._draft.tier_fast_model)
        if self._draft.tier_pro_provider is not None and self._draft.tier_pro_model is not None:
            settings.chat.tiers.pro = ModelRef(provider=self._draft.tier_pro_provider, model=self._draft.tier_pro_model)
        if self._draft.tier_max_provider is not None and self._draft.tier_max_model is not None:
            settings.chat.tiers.max = ModelRef(provider=self._draft.tier_max_provider, model=self._draft.tier_max_model)
        SettingsStore.save(settings)
        self._draft = ConfigDraft()
        self.refresh()
        if close_after_save:
            self.close()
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
        if self._view == "language":
            return self._render_language(width=width, height=height, toast_text=toast_text)
        if self._view == "model":
            return self._render_model(width=width, height=height, toast_text=toast_text)
        return self._render_list(width=width, height=height, toast_text=toast_text)

    def _render_list(self, *, width: int, height: int, toast_text: str) -> FormattedText:
        lines: list[tuple[str, str]] = []
        focus_line: int | None = None
        if toast_text:
            lines.append(("fg:#9ca3af", toast_text))
            lines.append(("", ""))
        PanelSearchRenderer.append_search_box(
            lines,
            width=width,
            state=self._list_search,
            placeholder="settings",
        )

        lines.append(("bold fg:#ffffff", f"  Config{self._dirty_suffix()}"))
        lines.append(("", ""))

        value_col = min(max(width // 2 + 6, 28), max(width - 20, 20))
        visible_items = self._visible_items()
        for idx, item in enumerate(visible_items):
            focused = idx == self._selected_index
            prefix = "❯ " if focused else "  "
            style = "bold fg:#4fc3f7" if focused else "fg:#d1d5db"
            label_part = f"  {prefix}{item.label}"
            padding = max(value_col - len(label_part), 2)
            line_text = f"{label_part}{' ' * padding}{item.value_text}"
            lines.append((style, _truncate(line_text, width)))
            if focused:
                focus_line = len(lines) - 1
        if not visible_items:
            lines.append(("fg:#9ca3af", "  No matching settings"))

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
        lines: list[tuple[str, str]] = []
        if toast_text:
            lines.append(("fg:#9ca3af", toast_text))
            lines.append(("", ""))
        lines.append(("bold fg:#ffffff", f"  Language{self._dirty_suffix()}"))
        lines.append(("", ""))
        lines.append(("fg:#d1d5db", "  Enter your preferred response and voice language:"))
        lines.append(("", ""))
        cursor_text = self._language_buffer + "_"
        lines.append(("bold fg:#4fc3f7", f"  > {cursor_text}"))
        lines.append(("", ""))
        lines.append(("fg:#6b7280", '  Leave empty for default (English)'))
        return _compose_panel(
            width=width,
            height=height,
            input_frame=self._input_frame,
            lines=lines,
            hint="Enter to confirm · Esc to cancel",
        )

    def _render_model(self, *, width: int, height: int, toast_text: str) -> FormattedText:
        lines: list[tuple[str, str]] = []
        focus_line: int | None = None
        if toast_text:
            lines.append(("fg:#9ca3af", toast_text))
            lines.append(("", ""))
        title = "Model" if self._model_target == "model" else f"Tier: {self._model_target.replace('tier_', '')}"
        PanelSearchRenderer.append_search_box(
            lines,
            width=width,
            state=self._model_search,
            placeholder="models",
        )
        lines.append(("bold fg:#ffffff", f"  Choose {title}{self._dirty_suffix()}"))
        lines.append(("", ""))

        choices = self._visible_model_choices()
        if not self._model_choices:
            lines.append(("fg:#9ca3af", "  No enabled models available"))
        elif not choices:
            lines.append(("fg:#9ca3af", "  No matching models"))
        else:
            # determine current model for marker
            current_label = self._current_model_label()
            for idx, choice in enumerate(choices):
                focused = idx == self._model_focus
                is_current = choice.label == current_label
                prefix = "❯ " if focused else "  "
                marker = "● " if is_current else "  "
                style = "bold fg:#4fc3f7" if focused else ("fg:#34d399" if is_current else "fg:#d1d5db")
                lines.append((style, f"  {prefix}{marker}{choice.label}"))
                if focused:
                    focus_line = len(lines) - 1

        return _compose_panel(
            width=width,
            height=height,
            input_frame=self._input_frame,
            lines=lines,
            hint="↑↓ to navigate · Enter to confirm · / to search · Esc to cancel",
            focus_line=focus_line,
            pinned_top_line_count=SEARCH_BOX_LINE_COUNT,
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
            ref = settings.chat.default
        elif target == "tier_fast":
            ref = settings.chat.tiers.fast
        elif target == "tier_pro":
            ref = settings.chat.tiers.pro
        elif target == "tier_max":
            ref = settings.chat.tiers.max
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
                return
            self._model_focus = min(self._model_focus, len(choices) - 1)


def _compose_panel(
        *,
        width: int,
        height: int,
        input_frame: InputFrameRenderer,
        lines: list[tuple[str, str]],
        hint: str,
        focus_line: int | None = None,
        pinned_top_line_count: int = 0,
) -> FormattedText:
    visible_lines = _scroll_lines(
        lines=lines,
        max_lines=_panel_body_window_size(height),
        focus_line=focus_line,
        pinned_top_line_count=pinned_top_line_count,
    )
    parts: list[tuple[str, str]] = []
    parts.extend((fragment[0], fragment[1]) for fragment in input_frame.render_top_border_formatted(width))
    if visible_lines:
        parts.append(("", "\n"))
        for index, (style, line) in enumerate(visible_lines):
            parts.append((style, _truncate(line, width)))
            if index != len(visible_lines) - 1:
                parts.append(("", "\n"))
    parts.append(("", "\n\n"))
    parts.append(("fg:#6b7280", _truncate(f"  {hint}", width)))
    return FormattedText(parts)


def _panel_body_window_size(height: int) -> int:
    return min(18, max(height - 6, 3))


def _scroll_lines(
        *,
        lines: list[tuple[str, str]],
        max_lines: int,
        focus_line: int | None,
        pinned_top_line_count: int = 0,
) -> list[tuple[str, str]]:
    if len(lines) <= max_lines:
        return lines
    if 0 < pinned_top_line_count < max_lines:
        pinned = lines[:pinned_top_line_count]
        body_lines = lines[pinned_top_line_count:]
        if not body_lines:
            return pinned[:max_lines]
        body_window = max_lines - pinned_top_line_count
        body_focus = None
        if focus_line is not None and focus_line >= pinned_top_line_count:
            body_focus = focus_line - pinned_top_line_count
        body_visible = _scroll_lines(
            lines=body_lines,
            max_lines=body_window,
            focus_line=body_focus,
            pinned_top_line_count=0,
        )
        return list(pinned) + body_visible
    target = 0 if focus_line is None else max(0, min(focus_line, len(lines) - 1))
    start = max(0, min(target - max_lines // 2, len(lines) - max_lines))
    end = start + max_lines
    visible = list(lines[start:end])
    if start > 0 and visible:
        visible[0] = ("fg:#6b7280", f"   ↑ {start} more above")
    if end < len(lines) and visible:
        remaining = len(lines) - end
        visible[-1] = ("fg:#6b7280", f"   ↓ {remaining} more below")
    return visible


def _truncate(text: str, width: int) -> str:
    limit = max(width, 1)
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:1]
    return text[: limit - 1] + "…"

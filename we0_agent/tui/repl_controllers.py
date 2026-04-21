from __future__ import annotations

import re
import time
from contextlib import suppress
from os.path import commonpath
from pathlib import Path
from urllib.parse import urlparse

from prompt_toolkit.application import Application
from prompt_toolkit.buffer import Buffer, CompletionState
from prompt_toolkit.completion import CompleteEvent, Completer, Completion, merge_completers
from prompt_toolkit.document import Document
from prompt_toolkit.layout import Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.widgets import TextArea

from we0_agent.common.domain.entities.permission import PermissionRequest
from we0_agent.common.domain.entities.question import QuestionAskedPayload
from we0_agent.core.project.instance import Instance
from we0_agent.tui.backend import ReplBackend
from we0_agent.tui.components.transcript_lines import RichStyleAdapter, TranscriptLineFactory
from we0_agent.tui.models import (
    CompletionSuggestion,
    CompletionSuggestionKind,
    InterruptDialogState,
    OverlayItem,
    OverlayState,
    PermissionDialogOption,
    PermissionDialogViewState,
    PermissionWorkerBadge,
    ReplViewState,
    ScreenMode,
    SurfaceName,
    TranscriptLine,
)
from we0_agent.tui.runtime import BackendSnapshot
from we0_agent.tui.console import console, render_markdown
from we0_agent.tui.prompt import (
    LocalFileMentionCompleter,
    PromptMode,
    SlashCommandCompleter,
    TeamMentionCompleter,
    get_current_prompt_indicator,
)


class ReplComposerController:
    _DECORATION_PREFIXES: tuple[str, ...] = ("+ ", "* ", "◇ ")
    _LINE_SELECTOR_ACTIVE_RE = re.compile(
        r"(?:(?<=^)|(?<=\s))@(?P<path>[^\s@]+)(?:#|:)(?:L)?(?P<selector>\d*(?:-(?:L)?\d*)?)$"
    )
    _COMPLETED_FILE_MENTION_RE = re.compile(
        r"(?:(?<=^)|(?<=\s))@(?P<path>[^\s@]+)(?P<trailing>\s?)$"
    )
    _EMPTY_COMPLETER: Completer = merge_completers([])

    @staticmethod
    def refresh_completer(*, backend: ReplBackend, composer: TextArea) -> None:
        mode, _status = get_current_prompt_indicator()
        if mode == PromptMode.AGENT:
            commands = backend.slash_commands_for_mode(mode)
            slash_completer = SlashCommandCompleter(commands)
            composer.buffer.completer = merge_completers([
                slash_completer,
                TeamMentionCompleter(lambda: backend.session_id),
                LocalFileMentionCompleter(Path.cwd()),
            ])
            return
        composer.buffer.completer = ReplComposerController._EMPTY_COMPLETER

    @staticmethod
    def sync_suggestions(*, state: ReplViewState, composer: TextArea) -> None:
        mode, _status = get_current_prompt_indicator()
        if mode == PromptMode.SHELL:
            state.composer.suggestions = []
            state.composer.selected_suggestion_index = 0
            composer.buffer.complete_state = None
            return
        if state.overlay.visible or state.search.open:
            state.composer.suggestions = []
            state.composer.selected_suggestion_index = 0
            composer.buffer.complete_state = None
            return

        completer = composer.buffer.completer
        if completer is None:
            state.composer.suggestions = []
            state.composer.selected_suggestion_index = 0
            composer.buffer.complete_state = None
            return

        completion_state = composer.buffer.complete_state
        if completion_state is not None:
            completions = list(completion_state.completions)
            selected_index = completion_state.complete_index or 0
        else:
            completions = list(completer.get_completions(
                composer.buffer.document,
                CompleteEvent(completion_requested=True),
            ))
            selected_index = 0

        if not completions:
            state.composer.suggestions = []
            state.composer.selected_suggestion_index = 0
            composer.buffer.complete_state = None
            return

        if ReplComposerController.exact_root_slash_match(
            composer=composer,
            completions=completions,
        ):
            state.composer.suggestions = []
            state.composer.selected_suggestion_index = 0
            composer.buffer.complete_state = None
            return

        text_before_cursor = composer.buffer.document.text_before_cursor
        preferred_agent_label = ReplComposerController._preferred_agent_completion_label(state)
        if preferred_agent_label:
            completions.sort(
                key=lambda completion: (
                    ReplComposerController.completion_label(completion=completion) != preferred_agent_label,
                )
            )
        state.composer.suggestions = [
            CompletionSuggestion(
                label=ReplComposerController.completion_label(
                    completion=completion,
                ),
                meta=completion.display_meta_text,
                kind=ReplComposerController.completion_suggestion_kind(
                    label=ReplComposerController.completion_label(
                        completion=completion,
                    ),
                    text_before_cursor=text_before_cursor,
                    meta=completion.display_meta_text,
                ),
            )
            for completion in completions
        ]
        state.composer.selected_suggestion_index = min(max(selected_index, 0), len(completions) - 1)
        composer.buffer.complete_state = None

    @staticmethod
    def _preferred_agent_completion_label(state: ReplViewState) -> str:
        if not state.sidebar.viewer_active:
            return ""
        snapshot = state.sidebar.task_snapshot
        if snapshot is None:
            return ""
        viewed_session_id = state.sidebar.viewed_transcript_session_id.strip()
        if viewed_session_id:
            for item in snapshot.items:
                if item.kind != "agent" or item.session_id.strip() != viewed_session_id:
                    continue
                owner = (item.owner_name.strip() or item.team_name.strip()).lstrip("@")
                if owner:
                    return f"@{owner}"
        return ""

    @staticmethod
    def completion_suggestion_kind(
            *,
            label: str,
            text_before_cursor: str,
            meta: str = "",
    ) -> CompletionSuggestionKind:
        if ReplComposerController.is_root_slash_context(text_before_cursor):
            return "command"
        mention_fragment = LocalFileMentionCompleter._extract_fragment(text_before_cursor)
        if mention_fragment is None:
            return "generic"
        normalized_meta = meta.lower()
        if (
            "teammate" in normalized_meta
            or "agent" in normalized_meta
            or "send message" in normalized_meta
        ):
            return "agent"
        if label.endswith("/"):
            return "directory"
        return "file"

    @staticmethod
    def composer_completion_active(
            *,
            application: Application[None] | None,
            composer: TextArea,
    ) -> bool:
        if application is not None and application.layout.current_control is not composer.control:
            return False
        return composer.buffer.complete_state is not None

    @staticmethod
    def move_composer_completion(*, state: ReplViewState, composer: TextArea, step: int) -> bool:
        suggestions = state.composer.suggestions
        if suggestions:
            count = len(suggestions)
            current = state.composer.selected_suggestion_index
            if current < 0:
                current = 0
            state.composer.selected_suggestion_index = (current + step) % count
            return True
        if composer.buffer.complete_state is not None:
            if step >= 0:
                composer.buffer.complete_next()
            else:
                composer.buffer.complete_previous()
            ReplComposerController.sync_suggestions(state=state, composer=composer)
            return True
        return False

    @staticmethod
    def begin_composer_completion_navigation(
            *,
            state: ReplViewState,
            composer: TextArea,
            step: int,
    ) -> bool:
        if step == 0:
            return False
        ReplComposerController.sync_suggestions(state=state, composer=composer)
        if not state.composer.suggestions:
            return False
        count = len(state.composer.suggestions)
        if step > 0:
            state.composer.selected_suggestion_index = 0
        else:
            state.composer.selected_suggestion_index = count - 1
        return True

    @staticmethod
    def current_completion(*, state: ReplViewState, composer: TextArea) -> Completion | None:
        if state.composer.suggestions:
            completer = composer.buffer.completer
            if completer is None:
                return None
            completions = list(completer.get_completions(
                composer.buffer.document,
                CompleteEvent(completion_requested=True),
            ))
        else:
            completion_state = composer.buffer.complete_state
            if completion_state is not None:
                completions = list(completion_state.completions)
            else:
                completer = composer.buffer.completer
                if completer is None:
                    return None
                completions = list(completer.get_completions(
                    composer.buffer.document,
                    CompleteEvent(completion_requested=True),
                ))
        if not completions:
            return None
        index = state.composer.selected_suggestion_index
        if index < 0:
            index = 0
        if index >= len(completions):
            index = len(completions) - 1
        return completions[index]

    @staticmethod
    def accept_composer_completion(*, state: ReplViewState, composer: TextArea) -> bool:
        completion = ReplComposerController.current_completion(state=state, composer=composer)
        if completion is None:
            return False
        document = composer.buffer.document
        start_position = document.cursor_position + completion.start_position
        start = max(0, min(start_position, len(document.text)))
        updated_text = f"{document.text[:start]}{completion.text}{document.text[document.cursor_position:]}"
        cursor_position = start + len(completion.text)
        composer.buffer.set_document(
            Document(text=updated_text, cursor_position=cursor_position),
            bypass_readonly=True,
        )
        composer.buffer.complete_state = None
        return True

    @staticmethod
    def exact_root_slash_match(
        *,
        composer: TextArea,
        completions: list[Completion] | None = None,
    ) -> bool:
        document = composer.buffer.document
        if document.text_after_cursor.strip():
            return False
        candidate_text = document.text.strip()
        if not candidate_text or not ReplComposerController.is_root_slash_context(document.text_before_cursor):
            return False
        resolved_completions = completions
        if resolved_completions is None:
            completion_state = composer.buffer.complete_state
            if completion_state is not None:
                resolved_completions = list(completion_state.completions)
            else:
                completer = composer.buffer.completer
                if completer is None:
                    return False
                resolved_completions = list(
                    completer.get_completions(
                        document,
                        CompleteEvent(completion_requested=True),
                    )
                )
        return any(
            candidate_text == ReplComposerController.normalized_completion_insert_text(completion)
            for completion in resolved_completions
        )

    @staticmethod
    def resolve_mention_path(path: str) -> Path | None:
        candidate = LocalFileMentionCompleter._LINE_SELECTOR_SUFFIX.sub("", path.strip()).rstrip("/")
        if not candidate:
            return None
        if candidate.startswith("~/"):
            resolved = Path.home() / candidate[2:]
        else:
            root = Path.cwd()
            path_obj = Path(candidate)
            if path_obj.is_absolute():
                resolved = path_obj
            else:
                resolved = root / path_obj
        with suppress(OSError):
            return resolved.resolve()
        return None

    @staticmethod
    def activate_file_line_selector(*, composer: TextArea) -> str | None:
        before = composer.buffer.text[:composer.buffer.cursor_position]
        after = composer.buffer.text[composer.buffer.cursor_position:]
        mention_match = ReplComposerController._COMPLETED_FILE_MENTION_RE.search(before)
        if mention_match is None:
            return "No completed @file mention near cursor"
        trailing = mention_match.group("trailing") or ""
        if not trailing and after and not after[0].isspace():
            return "No completed @file mention near cursor"

        raw_path = (mention_match.group("path") or "").strip()
        if not raw_path:
            return "No completed @file mention near cursor"
        if LocalFileMentionCompleter._LINE_SELECTOR_SUFFIX.search(raw_path):
            return "Line selector already active"

        mention_path = LocalFileMentionCompleter._LINE_SELECTOR_SUFFIX.sub("", raw_path).rstrip("/")
        if not mention_path:
            return "Current @mention is not a file"

        path_obj = ReplComposerController.resolve_mention_path(mention_path)
        if path_obj is None:
            return "Invalid @file path"
        if not path_obj.is_file():
            return "Current @mention is not a file"

        new_before = before[:mention_match.start()] + f"@{mention_path}:L"
        composer.buffer.set_document(
            Document(text=new_before + after, cursor_position=len(new_before)),
            bypass_readonly=True,
        )
        composer.buffer.complete_state = None
        return None

    @staticmethod
    def refresh_footer_hint(*, state: ReplViewState, composer: TextArea) -> None:
        mode, _status = get_current_prompt_indicator()
        text_before_cursor = composer.buffer.document.text_before_cursor
        if mode == PromptMode.SHELL:
            if composer.buffer.text.strip():
                state.footer_hint = ""
            else:
                state.footer_hint = ReplComposerController.default_footer_hint()
            return

        if mode == PromptMode.AGENT:
            completed_match = ReplComposerController._completed_file_mention_match(
                text_before_cursor=text_before_cursor,
                text_after_cursor=composer.buffer.document.text_after_cursor,
            )
            if composer.buffer.complete_state is not None:
                if ReplComposerController.is_root_slash_context(text_before_cursor):
                    state.footer_hint = "Tab / ↑↓ cycle slash commands"
                    return
                mention_fragment = LocalFileMentionCompleter._extract_fragment(text_before_cursor)
                if mention_fragment is not None:
                    state.footer_hint = "Tab / ↑↓ cycle @file mentions"
                    return

            line_match = ReplComposerController._LINE_SELECTOR_ACTIVE_RE.search(text_before_cursor)
            if line_match:
                state.footer_hint = "Line selector active: type 12 or 12-20"
                return

            if completed_match is not None:
                mention_path = (completed_match.group("path") or "").strip()
                path_obj = ReplComposerController.resolve_mention_path(mention_path)
                if path_obj is not None and path_obj.is_file():
                    state.footer_hint = "Ctrl-X adds :L line selector"
                    return

            mention_fragment = LocalFileMentionCompleter._extract_fragment(text_before_cursor)
            if mention_fragment is not None:
                state.footer_hint = "Tab autocompletes @file mentions"
                return

        if ReplComposerController.is_root_slash_context(text_before_cursor):
            state.footer_hint = "Tab autocompletes slash commands"
            return

        if composer.buffer.text.strip():
            state.footer_hint = ""
            return

        state.footer_hint = ReplComposerController.default_footer_hint()

    @staticmethod
    def default_footer_hint() -> str:
        return "? for shortcuts"

    @staticmethod
    def is_root_slash_context(text_before_cursor: str) -> bool:
        last_space = text_before_cursor.rfind(" ")
        token = text_before_cursor[last_space + 1:]
        prefix = text_before_cursor[: last_space + 1] if last_space != -1 else ""
        return not prefix.strip() and token.startswith("/")

    @staticmethod
    def _completed_file_mention_match(
            *,
            text_before_cursor: str,
            text_after_cursor: str,
    ) -> re.Match[str] | None:
        match = ReplComposerController._COMPLETED_FILE_MENTION_RE.search(text_before_cursor)
        if match is None:
            return None
        trailing = match.group("trailing") or ""
        if trailing:
            return match
        if text_after_cursor and not text_after_cursor[0].isspace():
            return None
        return match

    @staticmethod
    def normalized_completion_label(label: str) -> str:
        normalized = " ".join((label or "").split())
        for prefix in ReplComposerController._DECORATION_PREFIXES:
            if normalized.startswith(prefix):
                return normalized[len(prefix):]
        return normalized

    @staticmethod
    def completion_label(*, completion: Completion) -> str:
        meta = str(completion.display_meta_text or "")
        raw_label = completion.text.rstrip() or completion.display_text
        normalized = ReplComposerController.normalized_completion_label(raw_label)
        if normalized.startswith("/"):
            return normalized
        normalized_meta = meta.lower()
        if (
            "teammate" in normalized_meta
            or "agent" in normalized_meta
            or "send message" in normalized_meta
        ) and normalized:
            return f"@{normalized.lstrip('@')}"
        return normalized

    @staticmethod
    def normalized_completion_insert_text(completion: Completion) -> str:
        return " ".join((completion.text or "").rstrip().split())

    @staticmethod
    def should_skip_first_completion_on_navigation(
        *,
        composer: TextArea,
        completions: list[Completion],
    ) -> bool:
        if not completions:
            return False
        baseline = ReplComposerController.navigation_baseline(composer)
        if not baseline:
            return False
        return baseline == ReplComposerController.normalized_completion_insert_text(completions[0])

    @staticmethod
    def navigation_baseline(composer: TextArea) -> str:
        document = composer.buffer.document
        text_before_cursor = document.text_before_cursor
        if ReplComposerController.is_root_slash_context(text_before_cursor):
            return " ".join(document.text.strip().split())
        mention_fragment = LocalFileMentionCompleter._extract_fragment(text_before_cursor)
        if mention_fragment is not None:
            return " ".join(mention_fragment.strip().split())
        return " ".join(document.text.strip().split())


class ReplOverlayController:
    _INTERRUPT_KINDS = frozenset({"permission", "question"})
    _FILESYSTEM_PERMISSIONS = frozenset({"read", "glob", "grep", "lsp", "write", "edit"})
    _BASH_PERMISSIONS = frozenset({"bash"})
    _WEB_FETCH_PERMISSIONS = frozenset({"web_fetch"})
    _SKILL_PERMISSIONS = frozenset({"skill"})
    _QUESTION_PERMISSIONS = frozenset({"question"})
    _PLAN_ENTER_PERMISSIONS = frozenset({"plan_enter"})
    _PLAN_EXIT_PERMISSIONS = frozenset({"plan_exit"})

    @staticmethod
    def _is_prompt_input_active(state: ReplViewState) -> bool:
        deadline = state.prompt_input_active_until
        if deadline is None:
            return False
        if time.monotonic() > deadline:
            state.prompt_input_active_until = None
            return False
        return True

    @staticmethod
    def move_selection(*, overlay: OverlayState, step: int) -> bool:
        if not overlay.visible or not overlay.items or step == 0:
            return False
        target = min(
            max(overlay.selected_index + step, 0),
            len(overlay.items) - 1,
        )
        if target == overlay.selected_index:
            return False
        overlay.selected_index = target
        return True

    @staticmethod
    def selected_item(overlay: OverlayState) -> str | None:
        if not overlay.items:
            return None
        index = max(0, min(overlay.selected_index, len(overlay.items) - 1))
        return overlay.items[index].label

    @staticmethod
    def selected_value(overlay: OverlayState) -> str | None:
        if not overlay.items:
            return None
        index = max(0, min(overlay.selected_index, len(overlay.items) - 1))
        return overlay.items[index].value

    @staticmethod
    def close(overlay: OverlayState) -> None:
        overlay.visible = False
        overlay.kind = ""
        overlay.source_mode = ""
        overlay.loading = False
        overlay.search_active = False
        overlay.query = ""
        overlay.request_id = ""
        overlay.title = ""
        overlay.body = ""
        overlay.items = []
        overlay.detail_lines = []
        overlay.selected_index = 0
        overlay.original_text = ""
        overlay.original_cursor_position = 0
        overlay.original_mode = ""
        overlay.permission_dialog = None
        overlay.permission_input_mode = None
        overlay.permission_once_feedback = ""
        overlay.permission_reject_feedback = ""

    @staticmethod
    def open_help(overlay: OverlayState) -> None:
        overlay.visible = True
        overlay.kind = "help"
        overlay.title = "Shortcuts"
        overlay.body = "\n".join([
            "Ctrl-_  undo last edit",
            "Ctrl-L  redraw",
            "Ctrl-O  enter or leave transcript mode",
            "Esc p  model picker",
            "Ctrl-R  search recent prompts",
            "Ctrl-S  stash or restore prompt",
            "Shift-Tab  cycle approval mode",
            "!  for bash mode",
            "Ctrl-G  edit prompt in $EDITOR",
            "Ctrl-X Ctrl-E  edit prompt in $EDITOR",
            "Ctrl-X  add :L line selector to completed @file",
            "Tab  complete slash commands and @file mentions",
            "Shift-Enter / Opt-Enter  newline without submit",
            "Ctrl-T  show or hide task strip",
            "/  transcript search",
            "Transcript: [ dump to scrollback  v open in editor",
            "Transcript/task strip: ↑↓ or j/k line move",
            "Ctrl-N/P line move  Ctrl-U/D half-page",
            "Ctrl-B/F or b/Space page  g/G top/bottom",
            "Transcript: q / Esc / Ctrl-C leaves reading mode",
            "Enter  open selected task or submit input",
            "Esc  step back, close, interrupt, or clear input",
            "Esc Esc  rewind from empty prompt",
            "Ctrl-C  double-press to exit",
        ])
        overlay.items = []
        overlay.detail_lines = []
        overlay.selected_index = 0

    @staticmethod
    def focus_question_option(overlay: OverlayState, index: int) -> bool:
        if overlay.kind != "question":
            return False
        if index < 0 or index >= len(overlay.items):
            return False
        overlay.selected_index = index
        return True

    @staticmethod
    def refresh_detail(
            *,
            overlay: OverlayState,
            backend: ReplBackend,
            overlay_width: int,
    ) -> None:
        if overlay.kind == "command_palette":
            index = max(0, min(overlay.selected_index, len(overlay.items) - 1))
            if index >= len(overlay.items):
                overlay.detail_lines = []
                return
            value = overlay.items[index].value
            if value == "__screen__:doctor":
                overlay.detail_lines = ReplOverlayController._detail_lines_from_text(
                    "Open diagnostics and runtime environment details."
                )
                return
            description = backend.command_palette_description(value)
            overlay.detail_lines = (
                ReplOverlayController._detail_lines_from_text(description) if description else []
            )
            return

        if overlay.kind == "history_search":
            index = max(0, min(overlay.selected_index, len(overlay.items) - 1))
            if index >= len(overlay.items):
                overlay.detail_lines = []
                return
            item = overlay.items[index]
            text = item.value.strip()
            if not text:
                overlay.detail_lines = []
                return
            overlay.detail_lines = ReplOverlayController._history_detail_lines(text)
            return

        if overlay.kind == "model_picker":
            index = max(0, min(overlay.selected_index, len(overlay.items) - 1))
            if index >= len(overlay.items):
                overlay.detail_lines = []
                return
            item = overlay.items[index]
            preview = item.preview.strip()
            if not preview:
                overlay.detail_lines = ReplOverlayController._detail_lines_from_text(item.label)
                return
            overlay.detail_lines = ReplOverlayController._detail_lines_from_text(preview)
            return

        if overlay.kind == "rewind_mode":
            index = max(0, min(overlay.selected_index, len(overlay.items) - 1))
            if index >= len(overlay.items):
                overlay.detail_lines = []
                return
            item = overlay.items[index]
            detail = item.preview.strip() or item.description.strip()
            if not detail:
                overlay.detail_lines = []
                return
            overlay.detail_lines = ReplOverlayController._detail_lines_from_text(detail)
            return

        if overlay.kind == "permission":
            selected = ReplOverlayController.selected_value(overlay)
            permission_preview = {
                "once": "Approve this tool call only and keep the current permission policy unchanged.",
                "always": "Approve this call and persist the matching permission rule for later requests.",
                "reject": "Deny this request and return control to the model.",
            }
            detail = permission_preview.get(selected or "")
            if detail is None:
                overlay.detail_lines = []
                return
            overlay.detail_lines = ReplOverlayController._detail_lines_from_text(detail)
            return

        if overlay.kind == "question":
            index = max(0, min(overlay.selected_index, len(overlay.items) - 1))
            if index >= len(overlay.items):
                overlay.detail_lines = []
                return
            item = overlay.items[index]
            detail_lines: list[TranscriptLine] = []
            if item.description:
                detail_lines.extend(ReplOverlayController._detail_lines_from_text(item.description))
                detail_lines.append(
                    TranscriptLineFactory.single_style_line("", "class:overlay.preview")
                )
            if item.preview.strip():
                detail_lines.extend(
                    ReplOverlayController._detail_lines_from_markdown(
                        text=item.preview,
                        overlay_width=overlay_width,
                    )
                )
            else:
                detail_lines.extend(ReplOverlayController._detail_lines_from_text("No preview available."))
            overlay.detail_lines = detail_lines
            return

        overlay.detail_lines = []

    @staticmethod
    def rebuild_command_palette(*, overlay: OverlayState, backend: ReplBackend) -> None:
        if overlay.kind != "command_palette":
            return
        mode = PromptMode(overlay.source_mode or PromptMode.AGENT.value)
        query = overlay.query.strip().lower()
        screen_entries = [
            OverlayItem(
                label="doctor",
                value="__screen__:doctor",
                description="Open diagnostics screen",
                symbol="□",
            ),
        ]
        items: list[OverlayItem] = []
        for item in screen_entries:
            haystack = f"{item.label} {item.description}".lower()
            if query and query not in haystack:
                continue
            items.append(item)

        for entry in backend.command_palette_entries(mode=mode):
            haystack = f"{entry.value} {entry.description}".lower()
            if query and query not in haystack:
                continue
            items.append(
                OverlayItem(
                    label=entry.value,
                    value=entry.value,
                    description=entry.description,
                    symbol="/",
                )
            )

        overlay.items = items
        if not items:
            overlay.detail_lines = []
            overlay.selected_index = 0
            return
        overlay.selected_index = min(overlay.selected_index, len(items) - 1)

    @staticmethod
    def rebuild_history_search(*, overlay: OverlayState, history_entries: list[str]) -> None:
        if overlay.kind != "history_search":
            return

        query = overlay.query.strip().lower()
        exact_matches: list[OverlayItem] = []
        fuzzy_matches: list[OverlayItem] = []
        seen: set[str] = set()

        for entry in reversed(history_entries):
            text = entry.strip()
            if not text or text in seen:
                continue
            seen.add(text)

            normalized = " ".join(text.split())
            lowered = normalized.lower()
            if query and query not in lowered:
                if not ReplOverlayController._is_subsequence(lowered, query):
                    continue
                target = fuzzy_matches
            else:
                target = exact_matches

            first_line = text.splitlines()[0].strip()
            label = first_line if len(first_line) <= 80 else first_line[:79] + "…"
            description = f"{len(text.splitlines())} lines" if "\n" in text else ""
            target.append(
                OverlayItem(
                    label=label,
                    value=text,
                    description=description,
                )
            )

        overlay.items = [*exact_matches, *fuzzy_matches]
        overlay.selected_index = min(overlay.selected_index, max(len(overlay.items) - 1, 0))

    @staticmethod
    def _is_subsequence(text: str, query: str) -> bool:
        query_index = 0
        for character in text:
            if query_index >= len(query):
                break
            if character == query[query_index]:
                query_index += 1
        return query_index == len(query)

    @staticmethod
    def sync_pending_overlay(
            *,
            state: ReplViewState,
            composer: TextArea,
            snapshot: BackendSnapshot,
            backend: ReplBackend,
            overlay_width: int,
    ) -> None:
        dialogs = ReplOverlayController._interrupt_dialogs_from_snapshot(snapshot)
        state.active_interrupt = dialogs[0] if dialogs else None
        state.queued_interrupts = dialogs[1:]

        if ReplOverlayController._should_suppress_interrupt_dialogs(
                state=state,
                composer=composer,
                snapshot=snapshot,
        ):
            state.suppressed_dialog_count = (
                snapshot.pending_permission_count + snapshot.pending_question_count
            )
            state.suppressed_dialog_label = ReplOverlayController._suppressed_dialog_label(snapshot)
            if state.overlay.kind in {"permission", "question"}:
                ReplOverlayController.close(state.overlay)
            return

        state.suppressed_dialog_count = 0
        state.suppressed_dialog_label = ""

        if state.overlay.visible and state.overlay.kind not in ReplOverlayController._INTERRUPT_KINDS:
            return

        active_interrupt = state.active_interrupt
        if active_interrupt is None:
            if state.overlay.kind in ReplOverlayController._INTERRUPT_KINDS:
                ReplOverlayController.close(state.overlay)
            return

        ReplOverlayController._apply_interrupt_overlay(
            overlay=state.overlay,
            interrupt=active_interrupt,
            backend=backend,
            overlay_width=overlay_width,
        )

    @staticmethod
    def restore_active_interrupt_overlay(
            *,
            state: ReplViewState,
            composer: TextArea,
            backend: ReplBackend,
            overlay_width: int,
    ) -> None:
        if state.overlay.visible:
            return
        active_interrupt = state.active_interrupt
        if active_interrupt is None:
            return
        if ReplOverlayController._should_suppress_active_interrupt(state=state, composer=composer):
            return
        ReplOverlayController._apply_interrupt_overlay(
            overlay=state.overlay,
            interrupt=active_interrupt,
            backend=backend,
            overlay_width=overlay_width,
        )

    @staticmethod
    def _apply_interrupt_overlay(
            *,
            overlay: OverlayState,
            interrupt: InterruptDialogState,
            backend: ReplBackend,
            overlay_width: int,
    ) -> None:
        was_same_request = (
            overlay.visible
            and overlay.kind == interrupt.kind
            and overlay.request_id == interrupt.request_id
        )
        overlay.visible = True
        overlay.kind = interrupt.kind
        overlay.request_id = interrupt.request_id
        overlay.title = interrupt.title
        overlay.body = interrupt.body
        overlay.items = list(interrupt.items)
        overlay.permission_dialog = interrupt.permission_dialog
        if not was_same_request:
            overlay.selected_index = 0
            overlay.permission_input_mode = None
            overlay.permission_once_feedback = ""
            overlay.permission_reject_feedback = ""
        elif overlay.items:
            overlay.selected_index = min(overlay.selected_index, len(overlay.items) - 1)
        else:
            overlay.selected_index = 0
        ReplOverlayController.refresh_detail(
            overlay=overlay,
            backend=backend,
            overlay_width=overlay_width,
        )

    @staticmethod
    def _interrupt_dialogs_from_snapshot(snapshot: BackendSnapshot) -> list[InterruptDialogState]:
        dialogs: list[InterruptDialogState] = []
        permission_requests = snapshot.pending_permissions
        if not permission_requests and snapshot.pending_permission is not None:
            permission_requests = [snapshot.pending_permission]
        for request in permission_requests:
            dialogs.append(ReplOverlayController._permission_dialog(request))

        question_payloads = snapshot.pending_questions
        if not question_payloads and snapshot.pending_question is not None:
            question_payloads = [snapshot.pending_question]
        for payload in question_payloads:
            dialog = ReplOverlayController._question_dialog(payload)
            if dialog is not None:
                dialogs.append(dialog)
        return dialogs

    @staticmethod
    def _permission_dialog(request: PermissionRequest) -> InterruptDialogState:
        permission_dialog = ReplOverlayController._permission_view_state(request)
        return InterruptDialogState(
            kind="permission",
            request_id=request.id,
            title=permission_dialog.title,
            body=permission_dialog.subtitle,
            items=tuple(
                OverlayItem(
                    key_hint="",
                    label=option.label,
                    value=option.value,
                    description="",
                )
                for option in permission_dialog.options
            ),
            permission_dialog=permission_dialog,
        )

    @staticmethod
    def _permission_view_state(request: PermissionRequest) -> PermissionDialogViewState:
        worker_badge = ReplOverlayController._permission_worker_badge(request)
        if request.permission in ReplOverlayController._FILESYSTEM_PERMISSIONS:
            return ReplOverlayController._filesystem_permission_view_state(
                request=request,
                worker_badge=worker_badge,
            )
        if request.permission in ReplOverlayController._BASH_PERMISSIONS:
            return ReplOverlayController._bash_permission_view_state(
                request=request,
                worker_badge=worker_badge,
            )
        if request.permission in ReplOverlayController._WEB_FETCH_PERMISSIONS:
            return ReplOverlayController._web_fetch_permission_view_state(
                request=request,
                worker_badge=worker_badge,
            )
        if request.permission in ReplOverlayController._SKILL_PERMISSIONS:
            return ReplOverlayController._skill_permission_view_state(
                request=request,
                worker_badge=worker_badge,
            )
        if request.permission in ReplOverlayController._QUESTION_PERMISSIONS:
            return ReplOverlayController._question_permission_view_state(
                request=request,
                worker_badge=worker_badge,
            )
        if request.permission in ReplOverlayController._PLAN_ENTER_PERMISSIONS:
            return ReplOverlayController._plan_enter_permission_view_state(
                worker_badge=worker_badge,
            )
        if request.permission in ReplOverlayController._PLAN_EXIT_PERMISSIONS:
            return ReplOverlayController._plan_exit_permission_view_state(
                worker_badge=worker_badge,
            )
        title = request.permission.replace("_", " ").title()
        subtitle = (request.message or "").strip()
        if not subtitle and request.patterns:
            subtitle = ", ".join(request.patterns)
        return PermissionDialogViewState(
            variant="fallback",
            title=title or "Tool use",
            subtitle=subtitle,
            question="Do you want to proceed?",
            worker_badge=worker_badge,
            options=(
                PermissionDialogOption(
                    value="once",
                    label="Yes",
                    amend_target="once",
                    placeholder="and tell Claude what to do next",
                ),
                PermissionDialogOption(
                    value="always",
                    label="Yes, during this session",
                ),
                PermissionDialogOption(
                    value="reject",
                    label="No",
                    amend_target="reject",
                    placeholder="and tell Claude what to do differently",
                ),
            ),
        )

    @staticmethod
    def _bash_permission_view_state(
            *,
            request: PermissionRequest,
            worker_badge: PermissionWorkerBadge | None,
    ) -> PermissionDialogViewState:
        command = str(request.metadata.get("command") or "").strip()
        description = str(request.metadata.get("description") or "").strip()
        subtitle_parts = [
            part
            for part in (
                f"Bash({command})" if command else "",
                description if description and description != command else "",
            )
            if part
        ]
        message = (request.message or "").strip()
        if not subtitle_parts and message:
            subtitle_parts.append(message)
        if not subtitle_parts and request.patterns:
            subtitle_parts.append(", ".join(request.patterns))
        return PermissionDialogViewState(
            variant="bash",
            title="Bash command",
            subtitle="\n".join(part for part in subtitle_parts if part),
            question="Do you want to proceed?",
            worker_badge=worker_badge,
            options=(
                PermissionDialogOption(
                    value="once",
                    label="Yes",
                    amend_target="once",
                    placeholder="and tell Claude what to do next",
                ),
                PermissionDialogOption(
                    value="always",
                    label="Yes, don't ask again for this command",
                ),
                PermissionDialogOption(
                    value="reject",
                    label="No",
                    amend_target="reject",
                    placeholder="and tell Claude what to do differently",
                ),
            ),
        )

    @staticmethod
    def _web_fetch_permission_view_state(
            *,
            request: PermissionRequest,
            worker_badge: PermissionWorkerBadge | None,
    ) -> PermissionDialogViewState:
        raw_url = str(request.metadata.get("url") or "").strip()
        prompt = str(request.metadata.get("prompt") or "").strip()
        url = raw_url or (request.patterns[0].strip() if request.patterns else "")
        hostname = urlparse(url).hostname or ""
        subtitle_parts = [part for part in (f"Fetch({url})" if url else "", prompt) if part]
        return PermissionDialogViewState(
            variant="web_fetch",
            title="Fetch",
            subtitle="\n".join(subtitle_parts),
            question="Do you want to allow Claude to fetch this content?",
            worker_badge=worker_badge,
            options=(
                PermissionDialogOption(
                    value="once",
                    label="Yes",
                ),
                PermissionDialogOption(
                    value="always",
                    label=(
                        f"Yes, don't ask again for {hostname}"
                        if hostname
                        else "Yes, don't ask again for this domain"
                    ),
                ),
                PermissionDialogOption(
                    value="reject",
                    label="No",
                ),
            ),
        )

    @staticmethod
    def _skill_permission_view_state(
            *,
            request: PermissionRequest,
            worker_badge: PermissionWorkerBadge | None,
    ) -> PermissionDialogViewState:
        skill_name = str(request.patterns[0] if request.patterns else "").strip()
        title = f'Use skill "{skill_name}"?' if skill_name else "Use skill?"
        subtitle_parts = [
            "Claude may use instructions, code, or files from this Skill.",
        ]
        description = (request.message or "").strip()
        if description:
            subtitle_parts.append(description)
        return PermissionDialogViewState(
            variant="skill",
            title=title,
            subtitle="\n".join(subtitle_parts),
            question="Do you want to proceed?",
            worker_badge=worker_badge,
            options=(
                PermissionDialogOption(
                    value="once",
                    label="Yes",
                    amend_target="once",
                    placeholder="and tell Claude what to do next",
                ),
                PermissionDialogOption(
                    value="always",
                    label="Yes, don't ask again for this skill",
                ),
                PermissionDialogOption(
                    value="reject",
                    label="No",
                    amend_target="reject",
                    placeholder="and tell Claude what to do differently",
                ),
            ),
        )

    @staticmethod
    def _question_permission_view_state(
            *,
            request: PermissionRequest,
            worker_badge: PermissionWorkerBadge | None,
    ) -> PermissionDialogViewState:
        tool_name = str(request.patterns[0] if request.patterns else "").strip() or "AskUserQuestion"
        return PermissionDialogViewState(
            variant="question",
            title="Ask question",
            subtitle=tool_name,
            question="Do you want to let Claude ask a follow-up question?",
            worker_badge=worker_badge,
            options=(
                PermissionDialogOption(value="once", label="Yes"),
                PermissionDialogOption(
                    value="always",
                    label="Yes, don't ask again for this tool",
                ),
                PermissionDialogOption(value="reject", label="No"),
            ),
        )

    @staticmethod
    def _plan_enter_permission_view_state(
            *,
            worker_badge: PermissionWorkerBadge | None,
    ) -> PermissionDialogViewState:
        return PermissionDialogViewState(
            variant="plan_enter",
            title="Enter plan mode?",
            subtitle=(
                "Claude wants to enter plan mode to explore and design an "
                "implementation approach."
            ),
            question="Do you want to proceed?",
            worker_badge=worker_badge,
            options=(
                PermissionDialogOption(value="once", label="Yes, enter plan mode"),
                PermissionDialogOption(value="reject", label="No"),
            ),
        )

    @staticmethod
    def _plan_exit_permission_view_state(
            *,
            worker_badge: PermissionWorkerBadge | None,
    ) -> PermissionDialogViewState:
        return PermissionDialogViewState(
            variant="plan_exit",
            title="Exit plan mode?",
            subtitle="Claude wants to exit plan mode and start implementing.",
            question="Do you want to proceed?",
            worker_badge=worker_badge,
            options=(
                PermissionDialogOption(
                    value="once",
                    label="Yes, start implementing",
                    amend_target="once",
                    placeholder="and tell Claude what to do next",
                ),
                PermissionDialogOption(
                    value="reject",
                    label="No, keep planning",
                    amend_target="reject",
                    placeholder="and tell Claude what to do differently",
                ),
            ),
        )

    @staticmethod
    def _filesystem_permission_view_state(
            *,
            request: PermissionRequest,
            worker_badge: PermissionWorkerBadge | None,
    ) -> PermissionDialogViewState:
        raw_path = ReplOverlayController._filesystem_permission_path(request)
        normalized_path = raw_path or ""
        is_read_only = request.permission in {"read", "glob", "grep", "lsp"}
        title = "Read file" if is_read_only else "Edit file"
        call_name = "Read" if request.permission == "read" else request.permission.title()
        subtitle = f"{call_name}({normalized_path})" if normalized_path else (request.message or "").strip()
        if not subtitle and request.patterns:
            subtitle = ", ".join(request.patterns)
        session_label = (
            ReplOverlayController._filesystem_session_option_label(
                permission=request.permission,
                path=normalized_path,
            )
            if normalized_path
            else "Yes, during this session"
        )
        return PermissionDialogViewState(
            variant="filesystem",
            title=title,
            subtitle=subtitle,
            question="Do you want to proceed?",
            worker_badge=worker_badge,
            options=(
                PermissionDialogOption(
                    value="once",
                    label="Yes",
                    amend_target="once",
                    placeholder="and tell Claude what to do next",
                ),
                PermissionDialogOption(
                    value="always",
                    label=session_label,
                ),
                PermissionDialogOption(
                    value="reject",
                    label="No",
                    amend_target="reject",
                    placeholder="and tell Claude what to do differently",
                ),
            ),
        )

    @staticmethod
    def _permission_worker_badge(request: PermissionRequest) -> PermissionWorkerBadge | None:
        name = str(request.metadata.get("requesting_agent_name") or "").strip()
        if not name:
            return None
        color = str(request.metadata.get("requesting_agent_color") or "").strip()
        return PermissionWorkerBadge(name=name, color=color)

    @staticmethod
    def _filesystem_permission_path(request: PermissionRequest) -> str | None:
        if not request.patterns:
            return None
        candidate = str(request.patterns[0] or "").strip()
        if not candidate:
            return None
        if candidate.endswith("/*"):
            return candidate[:-2]
        return candidate

    @staticmethod
    def _filesystem_session_option_label(*, permission: str, path: str) -> str:
        if not path:
            return "Yes, during this session"
        try:
            worktree_root = Path(Instance.worktree()).expanduser().resolve()
            candidate = Path(path).expanduser().resolve()
            in_allowed_path = commonpath((worktree_root.as_posix(), candidate.as_posix())) == worktree_root.as_posix()
        except Exception:
            in_allowed_path = False
            candidate = Path(path).expanduser()
        if in_allowed_path:
            if permission in {"read", "glob", "grep", "lsp"}:
                return "Yes, during this session"
            return "Yes, allow all edits during this session"
        directory_name = (candidate.parent.name or "this directory").rstrip("/") + "/"
        if permission in {"read", "glob", "grep", "lsp"}:
            return f"Yes, allow reading from {directory_name} during this session"
        return f"Yes, allow all edits in {directory_name} during this session"

    @staticmethod
    def _question_dialog(payload: QuestionAskedPayload) -> InterruptDialogState | None:
        first = payload.questions[0] if payload.questions else None
        if first is None:
            return None
        return InterruptDialogState(
            kind="question",
            request_id=payload.id,
            title=first.header or "Question",
            body=first.question,
            items=tuple(
                OverlayItem(
                    key_hint=str(idx + 1),
                    label=option.label,
                    value=option.label,
                    description=option.description,
                    preview=option.preview or "",
                )
                for idx, option in enumerate(first.options[:4])
            ),
        )

    @staticmethod
    def _should_suppress_active_interrupt(*, state: ReplViewState, composer: TextArea) -> bool:
        if state.search.open:
            return False
        if state.focus_label != "composer":
            return False
        if not composer.buffer.text.strip():
            return False
        return ReplOverlayController._is_prompt_input_active(state)

    @staticmethod
    def current_interrupt_queue_size(state: ReplViewState) -> int:
        total = len(state.queued_interrupts)
        if state.active_interrupt is not None:
            total += 1
        return total

    @staticmethod
    def current_interrupt_queue_label(state: ReplViewState) -> str:
        active_interrupt = state.active_interrupt
        if active_interrupt is None:
            return ""
        total = ReplOverlayController.current_interrupt_queue_size(state)
        lead = "permission" if active_interrupt.kind == "permission" else "question"
        if total > 1:
            return f"Waiting for {lead}…  +{total - 1} more dialog(s)"
        return f"Waiting for {lead}…"

    @staticmethod
    def is_interrupt_overlay_visible(state: ReplViewState) -> bool:
        return state.overlay.visible and state.overlay.kind in ReplOverlayController._INTERRUPT_KINDS

    @staticmethod
    def overlay_queue_suffix(state: ReplViewState) -> str:
        if not ReplOverlayController.is_interrupt_overlay_visible(state):
            return ""
        queued = len(state.queued_interrupts)
        if queued <= 0:
            return ""
        return f"  ·  +{queued} queued"

    @staticmethod
    def close_interrupt_overlay(state: ReplViewState) -> None:
        if state.overlay.kind in ReplOverlayController._INTERRUPT_KINDS:
            ReplOverlayController.close(state.overlay)

    @staticmethod
    def _should_suppress_interrupt_dialogs(
            *,
            state: ReplViewState,
            composer: TextArea,
            snapshot: BackendSnapshot,
    ) -> bool:
        has_interrupt_dialogs = (
            snapshot.pending_permission_count > 0 or snapshot.pending_question_count > 0
        )
        if not has_interrupt_dialogs:
            return False
        if state.overlay.visible:
            return False
        if state.search.open:
            return False
        if state.focus_label != "composer":
            return False
        if not composer.buffer.text.strip():
            return False
        return ReplOverlayController._is_prompt_input_active(state)

    @staticmethod
    def _suppressed_dialog_label(snapshot: BackendSnapshot) -> str:
        dialogs = ReplOverlayController._interrupt_dialogs_from_snapshot(snapshot)
        if not dialogs:
            return ""
        total = len(dialogs)
        lead = "permission" if dialogs[0].kind == "permission" else "question"
        if total > 1:
            return f"Waiting for {lead}…  +{total - 1} more dialog(s)"
        return f"Waiting for {lead}…"

    @staticmethod
    def _detail_lines_from_text(*lines: str) -> list[TranscriptLine]:
        return [
            TranscriptLineFactory.single_style_line(line, "class:overlay.preview")
            for line in lines
        ]

    @staticmethod
    def _history_detail_lines(text: str, *, preview_rows: int = 6) -> list[TranscriptLine]:
        raw_lines = text.splitlines() or [text]
        if len(raw_lines) <= preview_rows:
            return ReplOverlayController._detail_lines_from_text(*raw_lines)

        visible_lines = raw_lines[: max(preview_rows - 1, 1)]
        overflow = len(raw_lines) - len(visible_lines)
        return ReplOverlayController._detail_lines_from_text(
            *visible_lines,
            f"… +{overflow} more lines",
        )

    @staticmethod
    def _detail_lines_from_markdown(*, text: str, overlay_width: int) -> list[TranscriptLine]:
        stripped = text.strip()
        if not stripped:
            return []
        rendered_lines = console.render_lines(
            render_markdown(stripped),
            console.options.update(width=overlay_width),
            pad=False,
            new_lines=False,
        )
        lines = [
            RichStyleAdapter.to_transcript_line(
                segments,
                fallback_style="class:overlay.preview",
                first_prefix_style="class:overlay.preview",
            )
            for segments in rendered_lines
        ]
        if lines:
            return lines
        return ReplOverlayController._detail_lines_from_text(*stripped.splitlines())


class ReplSurfaceController:
    @staticmethod
    def toggle_sidebar(
            *,
            application: Application[None] | None,
            state: ReplViewState,
            sidebar_control: FormattedTextControl,
            composer: TextArea,
    ) -> None:
        current_expanded = (
            bool(state.sidebar.user_override_visible)
            if state.sidebar.user_override_visible is not None
            else state.sidebar.visible
        )
        next_expanded = not current_expanded
        state.sidebar.user_override_visible = next_expanded
        state.sidebar.visible = next_expanded
        if state.sidebar.visible:
            ReplSurfaceController.focus_sidebar(
                application=application,
                state=state,
                sidebar_control=sidebar_control,
            )
            return
        if not state.sidebar.visible:
            state.footer_selection = "none"
        if not state.sidebar.visible and ReplSurfaceController._focused_control(application) is sidebar_control:
            ReplSurfaceController.focus_composer(
                application=application,
                state=state,
                composer=composer,
            )

    @staticmethod
    def focus_composer(
            *,
            application: Application[None] | None,
            state: ReplViewState,
            composer: TextArea,
    ) -> None:
        if application is not None:
            try:
                application.layout.focus(composer)
            except ValueError:
                return
        state.focus_label = "composer"
        preserve_task_footer = (
            state.footer_selection == "tasks"
            and not state.sidebar.visible
            and state.screen_mode == "prompt"
        )
        if not preserve_task_footer:
            state.footer_selection = "none"

    @staticmethod
    def focus_search(
            *,
            application: Application[None] | None,
            state: ReplViewState,
            search_field: TextArea,
    ) -> None:
        if not state.search.open:
            state.search.previous_query = state.search.query
            state.search.previous_match_count = state.search.match_count
            state.search.previous_current_index = state.search.current_index
        state.search.open = True
        search_field.buffer.set_document(
            Document(state.search.query, cursor_position=len(state.search.query)),
            bypass_readonly=True,
        )
        if application is not None:
            application.layout.focus(search_field)
        state.focus_label = "search"
        state.footer_selection = "none"

    @staticmethod
    def close_search(
            *,
            application: Application[None] | None,
            state: ReplViewState,
            search_field: TextArea,
            composer: TextArea,
            clear_query: bool,
            return_mode: ScreenMode = "prompt",
            transcript_window: Window | None = None,
            restore_previous: bool = False,
    ) -> None:
        state.search.open = False
        if restore_previous:
            search_field.buffer.set_document(
                Document(state.search.previous_query, cursor_position=len(state.search.previous_query)),
                bypass_readonly=True,
            )
            state.search.query = state.search.previous_query
            state.search.match_count = state.search.previous_match_count
            state.search.current_index = state.search.previous_current_index
        elif clear_query:
            state.search.query = ""
            state.search.match_count = 0
            state.search.current_index = 0
            search_field.buffer.set_document(Document(""), bypass_readonly=True)
        if return_mode == "transcript" and transcript_window is not None:
            ReplSurfaceController.focus_transcript(
                application=application,
                state=state,
                transcript_window=transcript_window,
            )
            return
        ReplSurfaceController.focus_composer(
            application=application,
            state=state,
            composer=composer,
        )

    @staticmethod
    def focus_palette(
            *,
            application: Application[None] | None,
            state: ReplViewState,
            palette_field: TextArea,
    ) -> None:
        if application is not None:
            application.layout.focus(palette_field)
        state.focus_label = "palette"
        state.footer_selection = "none"

    @staticmethod
    def focus_transcript(
            *,
            application: Application[None] | None,
            state: ReplViewState,
            transcript_window: Window,
    ) -> None:
        if application is not None:
            application.layout.focus(transcript_window)
        state.focus_label = "transcript"
        state.footer_selection = "none"

    @staticmethod
    def focus_sidebar(
            *,
            application: Application[None] | None,
            state: ReplViewState,
            sidebar_control: FormattedTextControl,
    ) -> None:
        if application is not None:
            application.layout.focus(sidebar_control)
        state.focus_label = "sidebar"
        state.footer_selection = (
            "tasks"
            if state.sidebar.visible and state.sidebar.task_snapshot is not None and state.sidebar.selected_index < 0
            else "none"
        )

    @staticmethod
    def sync_focus_label(
            *,
            application: Application[None] | None,
            state: ReplViewState,
            composer: TextArea,
            footer_control: FormattedTextControl,
            search_field: TextArea,
            palette_field: TextArea,
            transcript_control: FormattedTextControl,
            sidebar_control: FormattedTextControl,
            config_panel_control: FormattedTextControl,
            mcp_panel_control: FormattedTextControl,
            provider_panel_control: FormattedTextControl,
            resume_panel_control: FormattedTextControl,
            rewind_panel_control: FormattedTextControl,
            teams_panel_control: FormattedTextControl,
            btw_panel_control: FormattedTextControl,
    ) -> None:
        focused = ReplSurfaceController._focused_control(application)
        resolved = ReplSurfaceController._surface_for_control(
            control=focused,
            composer=composer,
            footer_control=footer_control,
            search_field=search_field,
            palette_field=palette_field,
            transcript_control=transcript_control,
            sidebar_control=sidebar_control,
            config_panel_control=config_panel_control,
            mcp_panel_control=mcp_panel_control,
            provider_panel_control=provider_panel_control,
            resume_panel_control=resume_panel_control,
            rewind_panel_control=rewind_panel_control,
            teams_panel_control=teams_panel_control,
            btw_panel_control=btw_panel_control,
        )
        if resolved is None:
            return
        state.focus_label = resolved
        if (
                resolved == "sidebar"
                and state.sidebar.visible
                and state.sidebar.task_snapshot is not None
                and state.sidebar.selected_index < 0
        ):
            state.footer_selection = "tasks"
            return
        if (
                resolved == "composer"
                and state.footer_selection == "tasks"
                and not state.sidebar.visible
        ):
            return
        state.footer_selection = "none"

    @staticmethod
    def _focused_control(application: Application[None] | None):
        if application is None:
            return None
        return application.layout.current_control

    @staticmethod
    def _surface_for_control(
            *,
            control,
            composer: TextArea,
            footer_control: FormattedTextControl,
            search_field: TextArea,
            palette_field: TextArea,
            transcript_control: FormattedTextControl,
            sidebar_control: FormattedTextControl,
            config_panel_control: FormattedTextControl,
            mcp_panel_control: FormattedTextControl,
            provider_panel_control: FormattedTextControl,
            resume_panel_control: FormattedTextControl,
            rewind_panel_control: FormattedTextControl,
            teams_panel_control: FormattedTextControl,
            btw_panel_control: FormattedTextControl,
    ) -> SurfaceName | None:
        if control is composer.control:
            return "composer"
        if control is footer_control:
            return "composer"
        if control is search_field.control:
            return "search"
        if control is palette_field.control:
            return "palette"
        if control is transcript_control:
            return "transcript"
        if control is sidebar_control:
            return "sidebar"
        if control is config_panel_control:
            return "config_panel"
        if control is mcp_panel_control:
            return "mcp_panel"
        if control is provider_panel_control:
            return "provider_panel"
        if control is resume_panel_control:
            return "resume_panel"
        if control is rewind_panel_control:
            return "rewind_panel"
        if control is teams_panel_control:
            return "teams_panel"
        if control is btw_panel_control:
            return "btw_panel"
        return None

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from we0_agent.tui.tasks.models import TaskSnapshot
from we0_agent.tui.clipboard import ImagePayload


SurfaceName = Literal[
    "composer",
    "search",
    "palette",
    "transcript",
    "sidebar",
    "config_panel",
    "mcp_panel",
    "provider_panel",
    "resume_panel",
    "rewind_panel",
    "tasks_panel",
    "teams_panel",
    "btw_panel",
]
FooterDisplayMode = Literal["context", "message"]
FooterSelection = Literal["none", "tasks"]
PermissionModeLabel = Literal["ask", "allow_once", "bypass", "reject"]
StickyPromptMode = Literal["default", "clicked"]
ScreenMode = Literal["prompt", "transcript"]
TeammateTreeMode = Literal["hidden", "expanded", "selecting"]
TranscriptActionKind = Literal[
    "none",
    "user",
    "assistant",
    "tool",
    "collapsed_tool",
    "team_notice",
]


@dataclass(slots=True, frozen=True)
class TranscriptChunk:
    text: str
    style: str = ""


@dataclass(slots=True, frozen=True)
class TranscriptLine:
    chunks: tuple[TranscriptChunk, ...]

    @property
    def plain_text(self) -> str:
        return "".join(chunk.text for chunk in self.chunks)


@dataclass(slots=True, frozen=True)
class TranscriptBlock:
    kind: str
    lines: tuple[TranscriptLine, ...]
    expanded_lines: tuple[TranscriptLine, ...] = ()
    source_message_id: str = ""
    source_role: str = ""
    continuation_group: str = ""
    counts_as_unseen_message: bool = False
    prompt_preview: str = ""
    display_meta: str = ""
    primary_action_text: str = ""
    primary_action_label: str = ""
    action_kind: TranscriptActionKind = "none"


@dataclass(slots=True, frozen=True)
class OverlayItem:
    label: str
    value: str
    description: str = ""
    preview: str = ""
    key_hint: str = ""
    symbol: str = ""


PermissionDialogVariant = Literal[
    "filesystem",
    "bash",
    "web_fetch",
    "skill",
    "question",
    "plan_enter",
    "plan_exit",
    "fallback",
]
PermissionDialogReplyValue = Literal["once", "always", "reject"]
PermissionDialogFeedbackTarget = Literal["once", "reject"]


@dataclass(slots=True, frozen=True)
class PermissionWorkerBadge:
    name: str
    color: str = ""


@dataclass(slots=True, frozen=True)
class PermissionDialogOption:
    value: PermissionDialogReplyValue
    label: str
    amend_target: PermissionDialogFeedbackTarget | None = None
    placeholder: str = ""


@dataclass(slots=True, frozen=True)
class PermissionDialogViewState:
    variant: PermissionDialogVariant = "fallback"
    title: str = "Tool use"
    subtitle: str = ""
    question: str = "Do you want to proceed?"
    worker_badge: PermissionWorkerBadge | None = None
    options: tuple[PermissionDialogOption, ...] = ()


@dataclass(slots=True)
class OverlayState:
    visible: bool = False
    kind: str = ""
    source_mode: str = ""
    loading: bool = False
    search_active: bool = False
    query: str = ""
    request_id: str = ""
    title: str = ""
    body: str = ""
    items: list[OverlayItem] = field(default_factory=list)
    detail_lines: list[TranscriptLine] = field(default_factory=list)
    selected_index: int = 0
    original_text: str = ""
    original_cursor_position: int = 0
    original_mode: str = ""
    permission_dialog: PermissionDialogViewState | None = None
    permission_input_mode: PermissionDialogFeedbackTarget | None = None
    permission_once_feedback: str = ""
    permission_reject_feedback: str = ""


@dataclass(slots=True, frozen=True)
class PromptLocalPickerLayoutState:
    show_title: bool = True
    search_mode: PromptLocalPickerSearchMode = "hidden"
    results_mode: PromptLocalPickerResultsMode = "hidden"
    show_hint: bool = False
    body_height: int = 0


@dataclass(slots=True, frozen=True)
class PromptDockLayoutState:
    top_gap_height: int = 1
    border_height: int = 2
    input_height: int = 1
    footer_height: int = 1


@dataclass(slots=True, frozen=True)
class InterruptDialogState:
    kind: str
    request_id: str
    title: str
    body: str
    items: tuple[OverlayItem, ...] = ()
    permission_dialog: PermissionDialogViewState | None = None


@dataclass(slots=True)
class SidebarState:
    visible: bool = False
    title: str = "Tasks"
    body: str = ""
    task_snapshot: TaskSnapshot | None = None
    item_limit: int = 8
    selected_index: int = -1
    viewed_index: int = 0
    viewer_active: bool = False
    viewed_transcript_session_id: str = ""
    user_override_visible: bool | None = None


CompletionSuggestionKind = Literal[
    "generic",
    "command",
    "file",
    "directory",
    "agent",
    "shell",
    "mcp_resource",
]
PromptLocalPickerSearchMode = Literal["hidden", "section", "inline"]
PromptLocalPickerResultsMode = Literal["hidden", "section", "plain"]


@dataclass(slots=True, frozen=True)
class CompletionSuggestion:
    label: str
    meta: str = ""
    kind: CompletionSuggestionKind = "generic"


@dataclass(slots=True, frozen=True)
class PendingImageAttachment:
    payload_type: str
    media_type: str
    data: str
    filename: str
    id: int = 0
    width: int | None = None
    height: int | None = None

    @staticmethod
    def from_payload(
        payload: ImagePayload,
        *,
        fallback_filename: str,
    ) -> PendingImageAttachment | None:
        media_type = str(payload.get("media_type") or "").strip().lower()
        data = str(payload.get("data") or "").strip()
        if not media_type.startswith("image/") or not data:
            return None
        filename = str(payload.get("filename") or fallback_filename).strip() or fallback_filename
        dimensions = payload.get("dimensions") or {}
        width = dimensions.get("width")
        height = dimensions.get("height")
        return PendingImageAttachment(
            id=int(payload.get("id") or 0),
            payload_type=str(payload.get("type") or "base64").strip() or "base64",
            media_type=media_type,
            data=data,
            filename=filename,
            width=int(width) if isinstance(width, int) else None,
            height=int(height) if isinstance(height, int) else None,
        )

    def to_user_input_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "type": self.payload_type,
            "media_type": self.media_type,
            "data": self.data,
            "filename": self.filename,
        }
        if self.width is not None and self.height is not None:
            payload["dimensions"] = {
                "width": self.width,
                "height": self.height,
            }
        return payload


@dataclass(slots=True, frozen=True)
class PendingPastedTextAttachment:
    id: int
    content: str
    line_count: int

    def to_user_input_payload(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "content": self.content,
            "line_count": self.line_count,
        }


@dataclass(slots=True, frozen=True)
class EditableQueuedUserInputRecall:
    text: str
    cursor_offset: int
    images: tuple[PendingImageAttachment, ...] = ()
    pasted_texts: tuple[PendingPastedTextAttachment, ...] = ()


QueuedCommandPreviewKind = Literal["agent", "shell", "task_notification", "summary"]


@dataclass(slots=True, frozen=True)
class QueuedCommandPreview:
    label: str
    kind: QueuedCommandPreviewKind = "agent"
    status: str = ""


@dataclass(slots=True, frozen=True)
class SessionTaskPreviewItem:
    id: str
    subject: str
    active_form: str = ""
    status: Literal["pending", "in_progress", "completed"] = "pending"
    blocked_by: tuple[str, ...] = ()
    owner: str | None = None


@dataclass(slots=True, frozen=True)
class PendingTeammateNotice:
    sender: str
    session_id: str = ""
    team_name: str = ""
    count: int = 1


@dataclass(slots=True)
class ComposerState:
    placeholder: str = "Message We0"
    mode_label: str = "Agent"
    status_label: str = "default"
    stashed_text: str = ""
    external_editor_active: bool = False
    pending_images: list[PendingImageAttachment] = field(default_factory=list)
    pending_pasted_texts: list[PendingPastedTextAttachment] = field(default_factory=list)
    queued_commands: list[QueuedCommandPreview] = field(default_factory=list)
    queued_command_total: int = 0
    suggestions: list[CompletionSuggestion] = field(default_factory=list)
    selected_suggestion_index: int = 0


@dataclass(slots=True)
class SearchState:
    open: bool = False
    query: str = ""
    match_count: int = 0
    current_index: int = 0
    previous_query: str = ""
    previous_match_count: int = 0
    previous_current_index: int = 0


@dataclass(slots=True)
class FooterFeatureState:
    tmux_control_mode: bool = False
    remote_label: str = ""
    bridge_label: str = ""
    pr_status_label: str = ""
    voice_status_label: str = ""
    selection_hint: str = ""


@dataclass(slots=True)
class ReplViewState:
    title: str = "We0 TUI"
    session_label: str = ""
    model_label: str = ""
    log_path: str = ""
    status_label: str = "idle"
    screen_mode: ScreenMode = "prompt"
    show_transcript_intro: bool = False
    focus_label: SurfaceName = "composer"
    busy: bool = False
    busy_started_at: float | None = None
    worker_wait_started_at: float | None = None
    spinner_frame: str = "·"
    thinking_enabled: bool = False
    permission_mode: PermissionModeLabel = "ask"
    transcript: str = ""
    transcript_blocks: list[TranscriptBlock] = field(default_factory=list)
    transcript_render_width: int = 0
    transcript_cursor: int = 0
    pending_user_echo: str = ""
    session_tasks: list[SessionTaskPreviewItem] = field(default_factory=list)
    pending_teammate_notices: list[PendingTeammateNotice] = field(default_factory=list)
    teammate_parent_session_available: bool = False
    footer_teammate_index: int = 0
    teammate_idle_started_at: dict[str, float] = field(default_factory=dict)
    teammate_completion_verbs: dict[str, str] = field(default_factory=dict)
    teammate_spinner_verbs: dict[str, str] = field(default_factory=dict)
    show_teammate_message_preview: bool = False
    teammate_tree_mode: TeammateTreeMode = "hidden"
    teammate_tree_index: int = -1
    prompt_input_active_until: float | None = None
    footer_display_mode: FooterDisplayMode = "context"
    footer_hint: str = "? for shortcuts"
    footer_status: str = ""
    footer_selection: FooterSelection = "none"
    suppressed_dialog_label: str = ""
    suppressed_dialog_count: int = 0
    context_tokens: int = 0
    task_count: int = 0
    active_agent_count: int = 0
    local_agent_count: int = 0
    active_shell_count: int = 0
    transcript_scroll_anchor_total_lines: int | None = None
    transcript_new_line_count: int = 0
    transcript_unseen_block_index: int | None = None
    transcript_unseen_anchor_message_id: str = ""
    transcript_unseen_message_count: int = 0
    transcript_sticky_prompt_mode: StickyPromptMode = "default"
    message_actions_block_index: int | None = None
    message_actions_expanded: bool = False
    sidebar: SidebarState = field(default_factory=SidebarState)
    composer: ComposerState = field(default_factory=ComposerState)
    overlay: OverlayState = field(default_factory=OverlayState)
    active_interrupt: InterruptDialogState | None = None
    queued_interrupts: list[InterruptDialogState] = field(default_factory=list)
    search: SearchState = field(default_factory=SearchState)
    footer_features: FooterFeatureState = field(default_factory=FooterFeatureState)

from __future__ import annotations

from dataclasses import dataclass

from we0_agent.common.domain.entities.permission import PermissionRequest
from we0_agent.new_ui.geometry import Size
from we0_agent.new_ui.host_types import CompletionItemLike, SlashCommandLike
from we0_agent.new_ui.surface_config import LiveSurfaceConfig, PromptSurfaceConfig
from we0_agent.new_ui.shell_adapter import ShellLiveViewAdapter, ShellPromptSessionAdapter
from we0_agent.new_ui.spec import BoxSlot, LiveOverlayKind
from we0_agent.ui.prompt_permission_panel import PromptPermissionPanel
from we0_agent.ui.tasks.session_summary import SessionTaskSummaryItem, SessionTaskSummarySnapshot
from we0_agent.ui.team_panel import TeamPanelMember, TeamPanelSnapshot
from we0_agent.ui.visualize import _PermissionPanel


@dataclass(frozen=True, slots=True)
class _SlashCommandStub(SlashCommandLike):
    name: str
    description: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _CompletionItemStub(CompletionItemLike):
    text: str
    display: str
    description: str


def test_shell_prompt_adapter_snapshot_tracks_prompt_permission_panel() -> None:
    adapter = ShellPromptSessionAdapter(session_id_provider=lambda: "prompt-session")
    adapter._legacy._prompt_permission_panel = PromptPermissionPanel(
        PermissionRequest(
            id="perm-1",
            session_id="prompt-session",
            permission="edit",
            patterns=["src/app.py"],
            message="Need to patch the file.",
        )
    )

    snapshot = adapter.snapshot(viewport=Size(80, 24))

    assert snapshot.page_state.prompt_permission_open is True
    assert snapshot.scene.context.layout.active_slot == BoxSlot.PANEL
    assert "prompt-panel-permission" in snapshot.scene.composition.tree.widget_ids()


def test_shell_prompt_adapter_snapshot_tracks_task_background_jobs() -> None:
    adapter = ShellPromptSessionAdapter(session_id_provider=lambda: "prompt-session")
    adapter._legacy._task_summary_snapshot = SessionTaskSummarySnapshot(
        session_id="prompt-session",
        items=(
            SessionTaskSummaryItem(
                id="7",
                subject="Index workspace",
                status="in_progress",
                owner="builder",
                blocked_by=(),
                blocks=(),
            ),
        ),
    )

    snapshot = adapter.snapshot(viewport=Size(80, 24))

    assert snapshot.runtime_snapshot.has_background_activity() is True
    assert snapshot.runtime_snapshot.background_jobs[0].title == "Index workspace"


def test_shell_prompt_adapter_status_tracks_waiting_hint() -> None:
    adapter = ShellPromptSessionAdapter(session_id_provider=lambda: "prompt-session")

    status = adapter.status()

    assert isinstance(status.waiting_hint_style, str)
    assert isinstance(status.waiting_hint_text, str)


def test_shell_prompt_adapter_accepts_typed_config() -> None:
    adapter = ShellPromptSessionAdapter(
        config=PromptSurfaceConfig(session_id_provider=lambda: "prompt-session")
    )

    snapshot = adapter.snapshot(viewport=Size(80, 24))

    assert snapshot.runtime_snapshot.session_id == "prompt-session"


def test_shell_prompt_adapter_accepts_protocol_slash_commands() -> None:
    adapter = ShellPromptSessionAdapter(
        config=PromptSurfaceConfig(
            session_id_provider=lambda: "prompt-session",
            agent_mode_slash_commands=(
                _SlashCommandStub(
                    name="team",
                    description="Open team panel",
                    aliases=("tm",),
                ),
            ),
        )
    )

    snapshot = adapter.snapshot(viewport=Size(80, 24))

    assert snapshot.runtime_snapshot.session_id == "prompt-session"


def test_shell_live_adapter_snapshot_tracks_overlay_lane_queue() -> None:
    adapter = ShellLiveViewAdapter(session_id="live-session", interactive_keyboard=True)
    adapter._legacy._enqueue_overlay(
        "permission",
        _PermissionPanel(
            call_id="perm-1",
            permission="edit",
            patterns=["src/app.py"],
            message="Need permission",
        ),
    )
    adapter._legacy.show_btw("What is happening?")

    snapshot = adapter.snapshot(viewport=Size(100, 28))
    active_overlay = snapshot.page_state.active_overlay()

    assert active_overlay is not None
    assert active_overlay.kind == LiveOverlayKind.PERMISSION
    assert len(snapshot.page_state.overlay_lane.queued) == 1
    assert snapshot.page_state.overlay_lane.queued[0].kind == LiveOverlayKind.BTW
    assert snapshot.scene.context.layout.active_slot == BoxSlot.OVERLAY
    assert "live-overlay-permission" in snapshot.scene.composition.tree.widget_ids()


def test_shell_live_adapter_snapshot_tracks_team_panel() -> None:
    adapter = ShellLiveViewAdapter(session_id="team-session", interactive_keyboard=True)
    adapter._legacy._team_panel_selection_active = True
    adapter._legacy._team_panel_selected_name = "analyst"
    adapter._legacy._team_panel_snapshot = TeamPanelSnapshot(
        team_name="demo",
        members=(
            TeamPanelMember(
                agent_name="analyst",
                session_id="team-session",
                status_kind="busy",
                status_text="Busy",
            ),
            TeamPanelMember(
                agent_name="reviewer",
                session_id="review-session",
                status_kind="idle",
                status_text="Idle",
            ),
        ),
    )

    snapshot = adapter.snapshot(viewport=Size(100, 28))

    assert snapshot.page_state.team_panel_open is True
    assert snapshot.scene.context.layout.active_slot == BoxSlot.PANEL
    assert "live-panel-team" in snapshot.scene.composition.tree.widget_ids()


def test_shell_live_adapter_status_tracks_team_notice_and_btw_visibility() -> None:
    adapter = ShellLiveViewAdapter(session_id="live-session", interactive_keyboard=True)
    adapter._legacy._team_notice_blocks = {
        "team-message-part:team-1": "notice 1",
        "team-message-part:team-2": "notice 2",
    }
    adapter._legacy.show_btw("What is happening?")

    status = adapter.status()

    assert set(status.rendered_team_notice_part_ids) == {"team-1", "team-2"}
    assert status.visible_btw_panel is True


def test_shell_live_adapter_accepts_typed_config() -> None:
    adapter = ShellLiveViewAdapter(
        config=LiveSurfaceConfig(session_id="live-session", interactive_keyboard=True)
    )

    snapshot = adapter.snapshot(viewport=Size(80, 24))

    assert snapshot.runtime_snapshot.session_id == "live-session"


def test_shell_live_adapter_accepts_protocol_completion_items() -> None:
    adapter = ShellLiveViewAdapter(
        config=LiveSurfaceConfig(
            session_id="live-session",
            interactive_keyboard=True,
            slash_completions=(
                _CompletionItemStub(
                    text="/tasks ",
                    display="/tasks",
                    description="List tasks",
                ),
            ),
        )
    )

    snapshot = adapter.snapshot(viewport=Size(80, 24))

    assert snapshot.runtime_snapshot.session_id == "live-session"

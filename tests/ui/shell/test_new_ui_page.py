from __future__ import annotations

from we0_agent.new_ui import (
    BoxSlot,
    BoxVisibility,
    CoverageMode,
    FocusPolicy,
    LiveOverlayKind,
    LivePageState,
    ModalKind,
    ModalPageState,
    OverlayLane,
    OverlayTicket,
    PromptPageState,
    PromptPanelKind,
    RootBoxResolver,
)


def test_overlay_lane_is_fifo() -> None:
    lane = OverlayLane()
    first = OverlayTicket(
        overlay_id="p1",
        kind=LiveOverlayKind.PERMISSION,
        owner_session_id="lead",
        scope_session_id="lead",
        created_at_ms=1,
    )
    second = OverlayTicket(
        overlay_id="q1",
        kind=LiveOverlayKind.QUESTION,
        owner_session_id="lead",
        scope_session_id="lead",
        created_at_ms=2,
    )
    third = OverlayTicket(
        overlay_id="b1",
        kind=LiveOverlayKind.BTW,
        owner_session_id="lead",
        scope_session_id="lead",
        created_at_ms=3,
    )

    state = lane.enqueue(first)
    assert state.active == first
    assert state.queued == ()

    state = lane.enqueue(second)
    assert state.active == first
    assert state.queued == (second,)

    state = lane.enqueue(third)
    assert state.active == first
    assert state.queued == (second, third)

    state = lane.close_active()
    assert state.active == second
    assert state.queued == (third,)

    state = lane.close_active()
    assert state.active == third
    assert state.queued == ()


def test_prompt_permission_beats_other_prompt_panels() -> None:
    layout = RootBoxResolver.resolve_prompt(
        PromptPageState(
            prompt_permission_open=True,
            tasks_open=True,
            mcp_open=True,
            team_panel_open=True,
        )
    )

    panel = layout.box(BoxSlot.PANEL)
    input_box = layout.box(BoxSlot.INPUT)
    footer = layout.box(BoxSlot.FOOTER)

    assert panel.payload == PromptPanelKind.PROMPT_PERMISSION.value
    assert panel.coverage == CoverageMode.COVER_INPUT
    assert input_box.visibility == BoxVisibility.COLLAPSED
    assert footer.visibility == BoxVisibility.VISIBLE
    assert layout.active_slot == BoxSlot.PANEL


def test_prompt_tasks_panel_replaces_input_and_footer() -> None:
    layout = RootBoxResolver.resolve_prompt(PromptPageState(tasks_open=True))

    panel = layout.box(BoxSlot.PANEL)
    input_box = layout.box(BoxSlot.INPUT)
    footer = layout.box(BoxSlot.FOOTER)

    assert panel.payload == PromptPanelKind.TASKS.value
    assert panel.coverage == CoverageMode.EXCLUSIVE
    assert input_box.visibility == BoxVisibility.COLLAPSED
    assert input_box.focus == FocusPolicy.BLOCKED
    assert footer.visibility == BoxVisibility.HIDDEN


def test_prompt_team_panel_keeps_input_visible() -> None:
    layout = RootBoxResolver.resolve_prompt(PromptPageState(team_panel_open=True))

    panel = layout.box(BoxSlot.PANEL)
    input_box = layout.box(BoxSlot.INPUT)

    assert panel.payload == PromptPanelKind.TEAM.value
    assert panel.coverage == CoverageMode.FLOW
    assert input_box.visibility == BoxVisibility.VISIBLE
    assert input_box.focus == FocusPolicy.ACTIVE
    assert layout.active_slot == BoxSlot.PANEL


def test_live_overlay_blocks_input_and_hides_team_panel_slot() -> None:
    lane = OverlayLane()
    lane.enqueue(
        OverlayTicket(
            overlay_id="q1",
            kind=LiveOverlayKind.QUESTION,
            owner_session_id="lead",
            scope_session_id="lead",
            created_at_ms=1,
        )
    )
    layout = RootBoxResolver.resolve_live(
        LivePageState(
            interactive=True,
            overlay_lane=lane.snapshot(),
            team_panel_open=True,
        )
    )

    overlay = layout.box(BoxSlot.OVERLAY)
    panel = layout.box(BoxSlot.PANEL)
    input_box = layout.box(BoxSlot.INPUT)
    footer_box = layout.box(BoxSlot.FOOTER)

    assert overlay.visibility == BoxVisibility.VISIBLE
    assert overlay.payload == LiveOverlayKind.QUESTION.value
    assert panel.visibility == BoxVisibility.HIDDEN
    assert input_box.visibility == BoxVisibility.COLLAPSED
    assert input_box.focus == FocusPolicy.BLOCKED
    assert footer_box.visibility == BoxVisibility.HIDDEN
    assert layout.active_slot == BoxSlot.OVERLAY


def test_modal_page_is_exclusive() -> None:
    layout = RootBoxResolver.resolve_modal(
        ModalPageState(kind=ModalKind.MODEL_SELECTOR)
    )

    modal = layout.box(BoxSlot.MODAL)
    input_box = layout.box(BoxSlot.INPUT)
    footer = layout.box(BoxSlot.FOOTER)

    assert modal.visibility == BoxVisibility.VISIBLE
    assert modal.coverage == CoverageMode.EXCLUSIVE
    assert input_box.visibility == BoxVisibility.COLLAPSED
    assert footer.visibility == BoxVisibility.HIDDEN
    assert layout.active_slot == BoxSlot.MODAL

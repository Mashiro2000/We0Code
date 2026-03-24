from __future__ import annotations

from we0_agent.new_ui.window import (
    InteractionOrigin,
    InteractionRequestContext,
    TeammateWindowPolicy,
    WindowReuseCoordinator,
    WindowRole,
)


def test_teammate_policy_bubbles_owner_to_lead_but_keeps_foreground_presenter() -> None:
    policy = TeammateWindowPolicy()

    route = policy.resolve_route(
        InteractionRequestContext(
            window_session_id="t2",
            source_session_id="sub-1",
            origin=InteractionOrigin.SUBAGENT,
            parent_session_id="t2",
            lead_session_id="lead",
            foreground_session_id="t2",
            presenter_candidates=("lead", "t2"),
        )
    )

    assert route.owner_session_id == "lead"
    assert route.presenter_session_id == "t2"
    assert route.bubble_chain == ("sub-1", "t2", "lead")


def test_window_reuse_coordinator_rebinds_same_window_shell() -> None:
    coordinator = WindowReuseCoordinator()

    first = coordinator.bind(window_id="w1", session_id="lead", role=WindowRole.LEAD)
    second = coordinator.bind(window_id="w1", session_id="t2", role=WindowRole.TEAMMATE)

    assert first.window_id == second.window_id
    assert second.bound_session_id == "t2"
    assert second.role == WindowRole.TEAMMATE

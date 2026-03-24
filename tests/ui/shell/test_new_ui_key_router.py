from __future__ import annotations

from we0_agent.new_ui.key_router import (
    DefaultShortcutProfile,
    KeyContext,
    KeyRouter,
    KeyScope,
    PlanShortcutProfile,
)
from we0_agent.new_ui.runtime_state import SessionMode


def test_key_router_prefers_overlay_scope_over_input() -> None:
    router = KeyRouter(profile=DefaultShortcutProfile())
    calls: list[str] = []
    router.register(
        scope=KeyScope.OVERLAY,
        handler_id="overlay",
        callback=lambda _ctx, key: calls.append(f"overlay:{key}") or True,
    )
    router.register(
        scope=KeyScope.INPUT,
        handler_id="input",
        callback=lambda _ctx, key: calls.append(f"input:{key}") or True,
    )

    result = router.dispatch(
        KeyContext(overlay_active=True, input_active=True),
        "Enter",
    )

    assert result.handled is True
    assert result.scope == KeyScope.OVERLAY
    assert calls == ["overlay:Enter"]


def test_key_router_reserved_scope_runs_first() -> None:
    router = KeyRouter(profile=DefaultShortcutProfile())
    calls: list[str] = []
    router.register(
        scope=KeyScope.RESERVED,
        handler_id="reserved",
        callback=lambda _ctx, key: calls.append(f"reserved:{key}") or False,
        priority=100,
    )
    router.register(
        scope=KeyScope.INPUT,
        handler_id="input",
        callback=lambda _ctx, key: calls.append(f"input:{key}") or True,
    )

    result = router.dispatch(KeyContext(input_active=True), "CtrlC")

    assert result.handled is True
    assert result.scope == KeyScope.INPUT
    assert calls == ["reserved:CtrlC", "input:CtrlC"]


def test_plan_profile_inserts_widget_scope_before_input() -> None:
    profile = PlanShortcutProfile()

    order = profile.scope_order(
        KeyContext(
            mode=SessionMode.PLAN,
            input_active=True,
        )
    )

    assert order.index(KeyScope.WIDGET) < order.index(KeyScope.INPUT)

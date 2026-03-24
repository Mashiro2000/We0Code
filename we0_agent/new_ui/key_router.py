from __future__ import annotations

from abc import ABC, abstractmethod
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import TypeAlias

from we0_agent.new_ui.runtime_state import SessionMode


class KeyScope(str, Enum):
    RESERVED = "reserved"
    MODAL = "modal"
    OVERLAY = "overlay"
    PANEL = "panel"
    WIDGET = "widget"
    INPUT = "input"
    FALLBACK = "fallback"


@dataclass(frozen=True, slots=True)
class KeyContext:
    mode: SessionMode = SessionMode.DEFAULT
    modal_active: bool = False
    overlay_active: bool = False
    panel_active: bool = False
    panel_blocks_input: bool = False
    widget_active: bool = False
    input_active: bool = True


@dataclass(frozen=True, slots=True)
class KeyHandlingResult:
    handled: bool
    scope: KeyScope | None = None
    handler_id: str = ""


KeyHandler: TypeAlias = Callable[[KeyContext, str], bool | KeyHandlingResult]


class ShortcutProfile(ABC):
    @abstractmethod
    def scope_order(self, context: KeyContext) -> tuple[KeyScope, ...]:
        raise NotImplementedError


class DefaultShortcutProfile(ShortcutProfile):
    def scope_order(self, context: KeyContext) -> tuple[KeyScope, ...]:
        order: list[KeyScope] = [KeyScope.RESERVED]
        if context.modal_active:
            order.extend((KeyScope.MODAL, KeyScope.FALLBACK))
            return tuple(order)
        if context.overlay_active:
            order.extend((KeyScope.OVERLAY, KeyScope.FALLBACK))
            return tuple(order)
        if context.panel_active:
            order.append(KeyScope.PANEL)
            if context.widget_active:
                order.append(KeyScope.WIDGET)
            if context.input_active and not context.panel_blocks_input:
                order.append(KeyScope.INPUT)
            order.append(KeyScope.FALLBACK)
            return tuple(order)
        if context.widget_active:
            order.append(KeyScope.WIDGET)
        if context.input_active:
            order.append(KeyScope.INPUT)
        order.append(KeyScope.FALLBACK)
        return tuple(order)


class PlanShortcutProfile(DefaultShortcutProfile):
    def scope_order(self, context: KeyContext) -> tuple[KeyScope, ...]:
        order = list(super().scope_order(context))
        if context.mode != SessionMode.PLAN:
            return tuple(order)
        if KeyScope.INPUT in order and KeyScope.WIDGET not in order:
            insert_at = order.index(KeyScope.INPUT)
            order.insert(insert_at, KeyScope.WIDGET)
        return tuple(order)


@dataclass(frozen=True, slots=True)
class RegisteredKeyHandler:
    handler_id: str
    callback: KeyHandler
    priority: int = 0


@dataclass(slots=True)
class KeyRouter:
    profile: ShortcutProfile = field(default_factory=DefaultShortcutProfile)
    _handlers: dict[KeyScope, list[RegisteredKeyHandler]] = field(
        default_factory=lambda: defaultdict(list),
        init=False,
    )

    def register(
            self,
            *,
            scope: KeyScope,
            handler_id: str,
            callback: KeyHandler,
            priority: int = 0,
    ) -> None:
        self._handlers[scope].append(
            RegisteredKeyHandler(
                handler_id=handler_id,
                callback=callback,
                priority=priority,
            )
        )
        self._handlers[scope].sort(key=lambda item: item.priority, reverse=True)

    def dispatch(self, context: KeyContext, key: str) -> KeyHandlingResult:
        for scope in self.profile.scope_order(context):
            handlers = self._handlers.get(scope, [])
            for handler in handlers:
                outcome = handler.callback(context, key)
                normalized = self._normalize_result(outcome, scope=scope, handler_id=handler.handler_id)
                if normalized.handled:
                    return normalized
        return KeyHandlingResult(handled=False)

    @staticmethod
    def _normalize_result(
            value: bool | KeyHandlingResult,
            *,
            scope: KeyScope,
            handler_id: str,
    ) -> KeyHandlingResult:
        if isinstance(value, KeyHandlingResult):
            if value.scope is not None and value.handler_id:
                return value
            return KeyHandlingResult(
                handled=value.handled,
                scope=value.scope or scope,
                handler_id=value.handler_id or handler_id,
            )
        return KeyHandlingResult(
            handled=bool(value),
            scope=scope if value else None,
            handler_id=handler_id if value else "",
        )

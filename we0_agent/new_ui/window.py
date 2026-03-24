from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum


class WindowRole(str, Enum):
    SOLO = "solo"
    LEAD = "lead"
    TEAMMATE = "teammate"


class InteractionOrigin(str, Enum):
    SELF = "self"
    SUBAGENT = "subagent"
    TEAMMATE = "teammate"


@dataclass(frozen=True, slots=True)
class WindowFeatureSet:
    supports_team_switch: bool
    supports_background_preview: bool
    supports_task_preview: bool
    supports_overlay_queue: bool
    supports_reuse: bool = True


@dataclass(frozen=True, slots=True)
class InteractionRequestContext:
    window_session_id: str
    source_session_id: str
    origin: InteractionOrigin = InteractionOrigin.SELF
    parent_session_id: str | None = None
    lead_session_id: str | None = None
    foreground_session_id: str | None = None
    presenter_candidates: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class InteractionRoute:
    owner_session_id: str
    presenter_session_id: str
    bubble_chain: tuple[str, ...]
    role: WindowRole


class WindowRolePolicy(ABC):
    role: WindowRole
    features: WindowFeatureSet

    @abstractmethod
    def resolve_route(self, context: InteractionRequestContext) -> InteractionRoute:
        raise NotImplementedError

    def can_reuse_window(self, current_session_id: str, next_session_id: str) -> bool:
        del current_session_id, next_session_id
        return self.features.supports_reuse

    @staticmethod
    def _resolve_presenter(
            *,
            owner_session_id: str,
            foreground_session_id: str | None,
            presenter_candidates: tuple[str, ...],
    ) -> str:
        if foreground_session_id and foreground_session_id in presenter_candidates:
            return foreground_session_id
        return owner_session_id


@dataclass(frozen=True, slots=True)
class SoloWindowPolicy(WindowRolePolicy):
    role: WindowRole = WindowRole.SOLO
    features: WindowFeatureSet = WindowFeatureSet(
        supports_team_switch=False,
        supports_background_preview=True,
        supports_task_preview=True,
        supports_overlay_queue=True,
    )

    def resolve_route(self, context: InteractionRequestContext) -> InteractionRoute:
        owner = context.source_session_id
        bubble_chain = (context.source_session_id,)
        if context.origin == InteractionOrigin.SUBAGENT and context.parent_session_id:
            owner = context.parent_session_id
            bubble_chain = (context.source_session_id, context.parent_session_id)
        presenter = self._resolve_presenter(
            owner_session_id=owner,
            foreground_session_id=context.foreground_session_id,
            presenter_candidates=context.presenter_candidates,
        )
        return InteractionRoute(
            owner_session_id=owner,
            presenter_session_id=presenter,
            bubble_chain=bubble_chain,
            role=self.role,
        )


@dataclass(frozen=True, slots=True)
class LeadWindowPolicy(WindowRolePolicy):
    role: WindowRole = WindowRole.LEAD
    features: WindowFeatureSet = WindowFeatureSet(
        supports_team_switch=True,
        supports_background_preview=True,
        supports_task_preview=True,
        supports_overlay_queue=True,
    )

    def resolve_route(self, context: InteractionRequestContext) -> InteractionRoute:
        owner = context.lead_session_id or context.window_session_id
        bubble_chain: list[str] = [context.source_session_id]
        if context.parent_session_id and context.parent_session_id != owner:
            bubble_chain.append(context.parent_session_id)
        if owner not in bubble_chain:
            bubble_chain.append(owner)
        presenter = self._resolve_presenter(
            owner_session_id=owner,
            foreground_session_id=context.foreground_session_id,
            presenter_candidates=context.presenter_candidates
                                 or tuple(filter(None, (context.window_session_id, owner))),
        )
        return InteractionRoute(
            owner_session_id=owner,
            presenter_session_id=presenter,
            bubble_chain=tuple(bubble_chain),
            role=self.role,
        )


@dataclass(frozen=True, slots=True)
class TeammateWindowPolicy(WindowRolePolicy):
    role: WindowRole = WindowRole.TEAMMATE
    features: WindowFeatureSet = WindowFeatureSet(
        supports_team_switch=True,
        supports_background_preview=True,
        supports_task_preview=True,
        supports_overlay_queue=True,
    )

    def resolve_route(self, context: InteractionRequestContext) -> InteractionRoute:
        owner = context.lead_session_id or context.parent_session_id or context.source_session_id
        bubble_chain: list[str] = [context.source_session_id]
        if context.parent_session_id and context.parent_session_id not in bubble_chain:
            bubble_chain.append(context.parent_session_id)
        if context.lead_session_id and context.lead_session_id not in bubble_chain:
            bubble_chain.append(context.lead_session_id)
        if owner not in bubble_chain:
            bubble_chain.append(owner)
        presenter = self._resolve_presenter(
            owner_session_id=owner,
            foreground_session_id=context.foreground_session_id,
            presenter_candidates=context.presenter_candidates
                                 or tuple(filter(None, (context.window_session_id, context.lead_session_id, owner))),
        )
        return InteractionRoute(
            owner_session_id=owner,
            presenter_session_id=presenter,
            bubble_chain=tuple(bubble_chain),
            role=self.role,
        )


@dataclass(frozen=True, slots=True)
class SessionWindow:
    window_id: str
    bound_session_id: str
    role: WindowRole
    features: WindowFeatureSet


@dataclass(slots=True)
class WindowPolicyRegistry:
    _policies: dict[WindowRole, WindowRolePolicy] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self._policies:
            return
        self._policies = {
            WindowRole.SOLO: SoloWindowPolicy(),
            WindowRole.LEAD: LeadWindowPolicy(),
            WindowRole.TEAMMATE: TeammateWindowPolicy(),
        }

    def get(self, role: WindowRole) -> WindowRolePolicy:
        return self._policies[role]


@dataclass(slots=True)
class SessionWindowFactory:
    registry: WindowPolicyRegistry = field(default_factory=WindowPolicyRegistry)

    def create(
            self,
            *,
            window_id: str,
            bound_session_id: str,
            role: WindowRole,
    ) -> SessionWindow:
        policy = self.registry.get(role)
        return SessionWindow(
            window_id=window_id,
            bound_session_id=bound_session_id,
            role=role,
            features=policy.features,
        )

    def rebind(
            self,
            window: SessionWindow,
            *,
            bound_session_id: str,
            role: WindowRole | None = None,
    ) -> SessionWindow:
        resolved_role = role or window.role
        policy = self.registry.get(resolved_role)
        return SessionWindow(
            window_id=window.window_id,
            bound_session_id=bound_session_id,
            role=resolved_role,
            features=policy.features,
        )


@dataclass(slots=True)
class WindowReuseCoordinator:
    factory: SessionWindowFactory = field(default_factory=SessionWindowFactory)
    registry: WindowPolicyRegistry = field(default_factory=WindowPolicyRegistry)
    _windows: dict[str, SessionWindow] = field(default_factory=dict)

    def bind(
            self,
            *,
            window_id: str,
            session_id: str,
            role: WindowRole,
    ) -> SessionWindow:
        existing = self._windows.get(window_id)
        if existing is None:
            created = self.factory.create(
                window_id=window_id,
                bound_session_id=session_id,
                role=role,
            )
            self._windows[window_id] = created
            return created
        policy = self.registry.get(existing.role)
        if policy.can_reuse_window(existing.bound_session_id, session_id):
            rebound = self.factory.rebind(existing, bound_session_id=session_id, role=role)
            self._windows[window_id] = rebound
            return rebound
        created = self.factory.create(
            window_id=window_id,
            bound_session_id=session_id,
            role=role,
        )
        self._windows[window_id] = created
        return created

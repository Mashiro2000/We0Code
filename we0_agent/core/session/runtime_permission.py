from __future__ import annotations

from we0_agent.common.domain.entities.permission import Ruleset


def _clone_ruleset(ruleset: Ruleset) -> Ruleset:
    return [rule.model_copy(deep=True) for rule in ruleset]


_STATE: dict[str, Ruleset] = {}


class SessionRuntimePermissionStore:
    @staticmethod
    def get(session_id: str) -> Ruleset | None:
        rules = _STATE.get(session_id)
        if rules is None:
            return None
        return _clone_ruleset(rules)

    @staticmethod
    def set(session_id: str, ruleset: Ruleset | None) -> None:
        if ruleset is None:
            _STATE.pop(session_id, None)
            return
        _STATE[session_id] = _clone_ruleset(ruleset)

    @staticmethod
    def clear(session_id: str) -> None:
        _STATE.pop(session_id, None)

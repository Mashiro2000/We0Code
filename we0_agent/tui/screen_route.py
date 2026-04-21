from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


ScreenRouteName = Literal["repl", "doctor", "resume"]


@dataclass(slots=True, frozen=True)
class ScreenRoute:
    name: ScreenRouteName
    session_id: str | None = None

    @staticmethod
    def repl(*, session_id: str | None = None) -> "ScreenRoute":
        return ScreenRoute(name="repl", session_id=session_id)

    @staticmethod
    def doctor() -> "ScreenRoute":
        return ScreenRoute(name="doctor")

    @staticmethod
    def resume(*, session_id: str | None = None) -> "ScreenRoute":
        return ScreenRoute(name="resume", session_id=session_id)

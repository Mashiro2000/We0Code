from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PromptSurfaceStatus:
    waiting_hint_style: str = ""
    waiting_hint_text: str = ""


@dataclass(frozen=True, slots=True)
class LiveSurfaceStatus:
    rendered_team_notice_part_ids: tuple[str, ...] = ()
    visible_btw_panel: bool = False

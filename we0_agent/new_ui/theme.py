from __future__ import annotations

import random
from dataclasses import dataclass, replace

_LOGO_STYLE_PALETTE: tuple[str, ...] = (
    "bold fg:#f8fafc",
    "bold fg:#67e8f9",
    "bold fg:#f472b6",
    "bold fg:#4ade80",
    "bold fg:#facc15",
    "bold fg:#60a5fa",
)

_FRAME_STYLE_PALETTE: tuple[str, ...] = (
    "fg:#67e8f9",
    "fg:#f472b6",
    "fg:#4ade80",
    "fg:#facc15",
    "fg:#60a5fa",
)

_TITLE_STYLE_PALETTE: tuple[str, ...] = (
    "bold fg:#f9a8d4",
    "bold fg:#f8fafc",
    "bold fg:#67e8f9",
    "bold fg:#f472b6",
    "bold fg:#facc15",
)

_GREETING_STYLE_PALETTE: tuple[str, ...] = (
    "bold fg:#f8fafc",
    "bold fg:#d1d5db",
    "bold fg:#67e8f9",
    "bold fg:#f9a8d4",
    "bold fg:#facc15",
)


@dataclass(frozen=True, slots=True)
class ChromeTheme:
    prompt_symbol: str = "❯"
    shell_prompt_symbol: str = "$"
    active_pointer: str = "❯"
    inactive_pointer: str = " "
    branch_prefix: str = "⎿"
    activity_bullet: str = "⏺"
    top_left: str = "╭"
    top_right: str = "╮"
    bottom_left: str = "╰"
    bottom_right: str = "╯"
    horizontal: str = "─"
    vertical: str = "│"
    footer_gap: int = 2
    panel_title_padding: int = 1
    overlay_margin_bottom: int = 1
    modal_margin: int = 2
    minimum_overlay_width: int = 24
    minimum_modal_width: int = 42
    dock_separator: str = "─"
    dock_inset: int = 1
    footer_separator: str = "·"
    hero_inset: int = 1
    hero_min_width: int = 68
    hero_max_width: int = 108
    hero_title: str = "we0 CLI"
    hero_logo_lines: tuple[str, ...] = (
        "    ██╗    ██╗███████╗ ·   ██████╗",
        "    ██║    ██║██╔════╝   ██╔^ ^ ██╗",
        "    ██║ █╗ ██║█████╗     ██║• • ██║",
        "    ██║███╗██║██╔══╝     ██║    ██║",
        "    ╚███╔███╔╝███████╗ · ╚██████╔╝",
        "     ╚══╝╚══╝ ╚══════╝    ╚═════╝",
    )
    chrome_border_style: str = "fg:#6b7280"
    hero_title_style: str = "bold fg:#f9a8d4"
    hero_greeting_style: str = "bold fg:#ffffff"
    hero_logo_style: str = "bold fg:#ffffff"
    hero_meta_style: str = "fg:#9ca3af"
    hero_tip_title_style: str = "bold fg:#e5e7eb"
    hero_tip_text_style: str = "fg:#f3f4f6"
    body_user_style: str = "bold fg:#f8fafc"
    body_assistant_style: str = "fg:#ffffff"
    body_system_style: str = "fg:#9ca3af"
    body_tool_style: str = "fg:#9ca3af"
    body_accent_style: str = "bold fg:#c084fc"
    body_info_style: str = "bold fg:#38bdf8"
    body_question_style: str = "fg:#e5e7eb"
    body_muted_style: str = "fg:#6b7280"
    input_separator_style: str = "fg:#6b7280"
    input_prompt_style: str = "bold fg:#ffffff"
    input_frame_label_style: str = "bold fg:#d1d5db"
    input_text_style: str = "fg:#ffffff"
    input_placeholder_style: str = "fg:#6b7280"
    cursor_style: str = "fg:#9ca3af"
    footer_text_style: str = "fg:#9ca3af"
    footer_muted_style: str = "fg:#6b7280"
    panel_border_style: str = "fg:#6b7280"
    panel_title_style: str = "bold fg:#f3f4f6"
    overlay_border_style: str = "fg:#6b7280"
    overlay_title_style: str = "bold fg:#4fc3f7"
    modal_border_style: str = "fg:#6b7280"
    modal_title_style: str = "bold fg:#93c5fd"
    choice_question_style: str = "fg:#f3f4f6"
    choice_active_style: str = "bold fg:#4fc3f7"
    choice_inactive_style: str = "fg:#d1d5db"
    choice_description_style: str = "fg:#9ca3af"
    command_active_style: str = "bold fg:#4fc3f7"
    command_inactive_style: str = "fg:#d1d5db"
    command_status_style: str = "fg:#6b7280"
    task_preview_style: str = "fg:#9ca3af"


class ThemeLibrary:
    @staticmethod
    def we0() -> ChromeTheme:
        return ChromeTheme()

    @staticmethod
    def we0_randomized() -> ChromeTheme:
        base = ChromeTheme()
        return replace(
            base,
            chrome_border_style=random.choice(_FRAME_STYLE_PALETTE),
            hero_title_style=random.choice(_TITLE_STYLE_PALETTE),
            hero_greeting_style=random.choice(_GREETING_STYLE_PALETTE),
            hero_logo_style=random.choice(_LOGO_STYLE_PALETTE),
        )

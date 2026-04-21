from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass

from we0_agent.common.settings.settings import SettingsStore
from we0_agent.common.settings.ui_theme import THEME_NAMES, ThemeName, ThemeSetting

def _hex(red: int, green: int, blue: int) -> str:
    return f"#{red:02x}{green:02x}{blue:02x}"

_HEX_BLACK = _hex(0, 0, 0)
_HEX_WHITE = _hex(255, 255, 255)
_RGB_USER_BLOCK_TEXT = _hex(30, 31, 34)
_DARK_USER_BLOCK_TEXT = _hex(224, 224, 224)
_CLAUDE_ORANGE = _hex(215, 119, 87)
_IDE_BLUE = _hex(71, 130, 200)
_DARK_INACTIVE = _hex(153, 153, 153)
_DARK_PERMISSION = _hex(177, 185, 249)
_DARK_PERMISSION_SCREEN = _hex(174, 213, 253)
_DARK_AUTO_ACCEPT = _hex(175, 135, 255)
_LIGHT_PERMISSION = _hex(87, 105, 247)
_LIGHT_PERMISSION_SCREEN = _hex(133, 133, 251)
_LIGHT_AUTO_ACCEPT = _hex(135, 0, 255)
_DARK_DALTONIZED_PERMISSION = _hex(153, 204, 255)
_LIGHT_DALTONIZED_PERMISSION = _hex(51, 102, 255)
_LIGHT_PROMPT_BORDER = _hex(112, 112, 112)
_LIGHT_SELECTION_BG = _hex(142, 170, 208)
_LIGHT_BASH_BACKGROUND = _hex(220, 216, 220)
_DALTONIZED_CLAUDE_ORANGE = _hex(255, 153, 51)
_DALTONIZED_CLAUDE_SHIMMER = _hex(255, 183, 101)
_DARK_DALTONIZED_BLUE = _hex(51, 153, 255)
_DARK_DALTONIZED_RED = _hex(255, 102, 102)
_DARK_DALTONIZED_WARNING = _hex(255, 204, 0)
_DARK_DALTONIZED_BLUE_SHIMMER = _hex(183, 224, 255)
_LIGHT_DALTONIZED_RED = _hex(204, 0, 0)
_LIGHT_DALTONIZED_BLUE_SHIMMER = _hex(101, 152, 255)
_LIGHT_DALTONIZED_BLUE = _hex(0, 102, 204)
_DEFAULT_SUBAGENT_BLUE = _hex(37, 99, 235)

_COMMON_DARK_LAYOUT_FIELDS = {
    "header_bg": _hex(20, 20, 20),
    "transcript_bg": _HEX_BLACK,
    "surface_bg": _HEX_BLACK,
}
_COMMON_LIGHT_LAYOUT_FIELDS = {
    "header_bg": _hex(230, 230, 230),
    "transcript_bg": _hex(244, 244, 244),
    "surface_bg": _hex(244, 244, 244),
}
_COMMON_DARK_CHAT_SURFACE_FIELDS = {
    "selection_bg": _hex(38, 79, 120),
    "message_actions_background": _hex(44, 50, 62),
    "bash_message_background_color": _hex(65, 60, 65),
}
_COMMON_DARK_THEME_FIELDS = {
    "subtle": _hex(80, 80, 80),
    "background": _hex(0, 204, 204),
    "fast_mode": _hex(255, 120, 20),
    "prompt_border": _hex(136, 136, 136),
    "memory_background_color": _hex(55, 65, 70),
}
_COMMON_LIGHT_THEME_FIELDS = {
    "subtle": _hex(175, 175, 175),
    "background": _hex(0, 153, 153),
    "fast_mode": _hex(255, 106, 0),
    "prompt_border": _LIGHT_PROMPT_BORDER,
    "memory_background_color": _hex(204, 216, 220),
}
_COMMON_RGB_RAINBOW_FIELDS = {
    "rainbow_red": _hex(235, 95, 87),
    "rainbow_orange": _hex(245, 139, 87),
    "rainbow_yellow": _hex(250, 195, 95),
    "rainbow_green": _hex(145, 200, 130),
    "rainbow_blue": _hex(130, 170, 220),
    "rainbow_indigo": _hex(155, 130, 200),
    "rainbow_violet": _hex(200, 130, 180),
}
_COMMON_DEFAULT_SUBAGENT_FIELDS = {
    "red_for_subagents_only": _hex(220, 38, 38),
    "blue_for_subagents_only": _DEFAULT_SUBAGENT_BLUE,
    "green_for_subagents_only": _hex(22, 163, 74),
    "yellow_for_subagents_only": _hex(202, 138, 4),
    "purple_for_subagents_only": _hex(147, 51, 234),
    "orange_for_subagents_only": _hex(234, 88, 12),
    "pink_for_subagents_only": _hex(219, 39, 119),
    "cyan_for_subagents_only": _hex(8, 145, 178),
}
_COMMON_ANSI_RAINBOW_FIELDS = {
    "rainbow_red": "ansired",
    "rainbow_orange": "ansibrightred",
    "rainbow_yellow": "ansiyellow",
    "rainbow_green": "ansigreen",
    "rainbow_blue": "ansicyan",
    "rainbow_indigo": "ansiblue",
    "rainbow_violet": "ansimagenta",
}


@dataclass(slots=True, frozen=True)
class StructuredDiffPalette:
    foreground: str
    add_line_bg: str | None
    add_word_bg: str | None
    add_decoration: str
    delete_line_bg: str | None
    delete_word_bg: str | None
    delete_decoration: str
    keyword: str
    storage: str
    built_in: str
    literal: str
    string: str
    title: str
    params: str
    comment: str
    variable: str
    punctuation: str
    removed_content_dimmed: bool = False


def _monokai_structured_diff_palette(
        *,
        add_line_bg: str,
        add_word_bg: str,
        add_decoration: str,
) -> StructuredDiffPalette:
    return StructuredDiffPalette(
        foreground=_hex(248, 248, 242),
        add_line_bg=add_line_bg,
        add_word_bg=add_word_bg,
        add_decoration=add_decoration,
        delete_line_bg=_hex(61, 1, 0),
        delete_word_bg=_hex(92, 2, 0),
        delete_decoration=_hex(220, 90, 90),
        keyword=_hex(249, 38, 114),
        storage=_hex(102, 217, 239),
        built_in=_hex(166, 226, 46),
        literal=_hex(190, 132, 255),
        string=_hex(230, 219, 116),
        title=_hex(166, 226, 46),
        params=_hex(253, 151, 31),
        comment=_hex(117, 113, 94),
        variable=_HEX_WHITE,
        punctuation=_hex(248, 248, 242),
    )


def _github_structured_diff_palette(
        *,
        add_line_bg: str,
        add_word_bg: str,
        add_decoration: str,
) -> StructuredDiffPalette:
    return StructuredDiffPalette(
        foreground=_hex(51, 51, 51),
        add_line_bg=add_line_bg,
        add_word_bg=add_word_bg,
        add_decoration=add_decoration,
        delete_line_bg=_hex(255, 220, 220),
        delete_word_bg=_hex(255, 199, 199),
        delete_decoration=_hex(207, 34, 46),
        keyword=_hex(167, 29, 93),
        storage=_hex(167, 29, 93),
        built_in=_hex(0, 134, 179),
        literal=_hex(0, 134, 179),
        string=_hex(24, 54, 145),
        title=_hex(121, 93, 163),
        params=_hex(0, 134, 179),
        comment=_hex(150, 152, 150),
        variable=_hex(0, 134, 179),
        punctuation=_hex(51, 51, 51),
    )


def _ansi_structured_diff_palette() -> StructuredDiffPalette:
    return StructuredDiffPalette(
        foreground="ansiwhite",
        add_line_bg=None,
        add_word_bg=None,
        add_decoration="ansibrightgreen",
        delete_line_bg=None,
        delete_word_bg=None,
        delete_decoration="ansibrightred",
        keyword="ansibrightmagenta",
        storage="ansibrightcyan",
        built_in="ansibrightcyan",
        literal="ansibrightblue",
        string="ansibrightgreen",
        title="ansibrightyellow",
        params="ansibrightblue",
        comment="ansibrightblack",
        variable="ansiwhite",
        punctuation="ansiwhite",
        removed_content_dimmed=True,
    )


@dataclass(slots=True, frozen=True)
class ThemePalette:
    header_bg: str
    transcript_bg: str
    surface_bg: str
    user_message_background: str
    selection_bg: str
    message_actions_background: str
    bash_message_background_color: str
    text: str
    inverse_text: str
    inactive: str
    subtle: str
    permission: str
    auto_accept: str
    plan_mode: str
    ide: str
    remember: str
    background: str
    suggestion: str
    success: str
    error: str
    warning: str
    merged: str
    fast_mode: str
    claude: str
    claude_shimmer: str
    claude_blue_for_system_spinner: str
    claude_blue_shimmer_for_system_spinner: str
    prompt_border: str
    bash_border: str
    diff_added: str
    diff_removed: str
    diff_added_word: str
    diff_removed_word: str
    memory_background_color: str
    structured_diff: StructuredDiffPalette
    red_for_subagents_only: str
    blue_for_subagents_only: str
    green_for_subagents_only: str
    yellow_for_subagents_only: str
    purple_for_subagents_only: str
    orange_for_subagents_only: str
    pink_for_subagents_only: str
    cyan_for_subagents_only: str
    clawd_body: str
    user_message_background_hover: str
    rainbow_red: str
    rainbow_orange: str
    rainbow_yellow: str
    rainbow_green: str
    rainbow_blue: str
    rainbow_indigo: str
    rainbow_violet: str

    @property
    def team_lead(self) -> str:
        return self.cyan_for_subagents_only

    @property
    def teammate_palette(self) -> tuple[str, ...]:
        return (
            self.red_for_subagents_only,
            self.blue_for_subagents_only,
            self.green_for_subagents_only,
            self.yellow_for_subagents_only,
            self.purple_for_subagents_only,
            self.orange_for_subagents_only,
            self.pink_for_subagents_only,
            self.cyan_for_subagents_only,
        )

    @property
    def user_message_text_color(self) -> str:
        if self.user_message_background == "ansibrightblack":
            return "ansiwhite"
        if self.transcript_bg == _HEX_BLACK:
            return _DARK_USER_BLOCK_TEXT
        return self.text

    @property
    def content_text_color(self) -> str:
        return self.text

    @property
    def cursor_block_bg(self) -> str:
        if self.transcript_bg == _HEX_BLACK:
            return _hex(216, 216, 216)
        return _hex(188, 188, 188)

    @property
    def cursor_block_fg(self) -> str:
        if self.text.startswith("ansi"):
            return "ansiblack"
        return _HEX_BLACK

    @property
    def input_plane_text_color(self) -> str:
        if self.text.startswith("ansi"):
            return "ansiwhite"
        return _HEX_WHITE

    @property
    def tool_diff_foreground(self) -> str:
        if self.transcript_bg == _HEX_BLACK and not self.text.startswith("ansi"):
            return self.structured_diff.foreground
        return self.text

    @property
    def tool_diff_added_fg(self) -> str:
        if self.structured_diff.add_line_bg is None:
            return self.inactive
        return self.tool_diff_foreground

    @property
    def tool_diff_added_word_fg(self) -> str:
        if self.structured_diff.add_line_bg is None:
            return self.diff_added_word
        return self.tool_diff_foreground

    @property
    def tool_diff_removed_fg(self) -> str:
        if self.structured_diff.add_line_bg is None:
            return self.inactive
        return self.tool_diff_foreground

    @property
    def tool_diff_removed_word_fg(self) -> str:
        if self.structured_diff.add_line_bg is None:
            return self.diff_removed_word
        return self.tool_diff_foreground

    @property
    def tool_diff_added_decoration_fg(self) -> str:
        if self.structured_diff.add_line_bg is None:
            return self.diff_added_word
        return self.tool_diff_foreground

    @property
    def tool_diff_removed_decoration_fg(self) -> str:
        if self.structured_diff.add_line_bg is None:
            return self.diff_removed_word
        return self.tool_diff_foreground

    @property
    def tool_diff_added_bg(self) -> str:
        if self.structured_diff.add_line_bg is None:
            return ""
        return self.diff_added

    @property
    def tool_diff_added_word_bg(self) -> str:
        if self.structured_diff.add_line_bg is None:
            return ""
        return self.diff_added_word

    @property
    def tool_diff_removed_bg(self) -> str:
        if self.structured_diff.add_line_bg is None:
            return ""
        return self.diff_removed

    @property
    def tool_diff_removed_word_bg(self) -> str:
        if self.structured_diff.add_line_bg is None:
            return ""
        return self.diff_removed_word

    @property
    def tool_diff_removed_dimmed(self) -> bool:
        if self.structured_diff.add_line_bg is None:
            return True
        return False

    @property
    def picker_diff_foreground(self) -> str:
        return self.tool_diff_foreground

    @property
    def picker_diff_added_bg(self) -> str:
        return self.tool_diff_added_bg

    @property
    def picker_diff_added_word_bg(self) -> str:
        return self.tool_diff_added_word_bg

    @property
    def picker_diff_removed_bg(self) -> str:
        return self.tool_diff_removed_bg

    @property
    def picker_diff_removed_word_bg(self) -> str:
        return self.tool_diff_removed_word_bg

    @property
    def picker_diff_removed_dimmed(self) -> bool:
        return self.tool_diff_removed_dimmed


@dataclass(slots=True, frozen=True)
class ThemeOption:
    value: ThemeSetting
    label: str
    description: str


class SystemThemeResolver:
    @staticmethod
    def resolve_auto() -> ThemeName:
        if sys.platform == "darwin":
            try:
                result = subprocess.run(
                    ["defaults", "read", "-g", "AppleInterfaceStyle"],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=0.5,
                )
                if result.returncode == 0 and "dark" in result.stdout.strip().lower():
                    return "dark"
                return "light"
            except Exception:
                return "dark"
        return "dark"


class TuiThemeCatalog:
    _DARK = ThemePalette(
        **_COMMON_DARK_LAYOUT_FIELDS,
        **_COMMON_DARK_CHAT_SURFACE_FIELDS,
        user_message_background=_hex(55, 55, 55),
        text=_HEX_WHITE,
        inverse_text=_HEX_BLACK,
        **_COMMON_DARK_THEME_FIELDS,
        inactive=_DARK_INACTIVE,
        permission=_DARK_PERMISSION,
        auto_accept=_DARK_AUTO_ACCEPT,
        plan_mode=_hex(72, 150, 140),
        ide=_IDE_BLUE,
        remember=_DARK_PERMISSION,
        suggestion=_DARK_PERMISSION,
        success=_hex(78, 186, 101),
        error=_hex(255, 107, 128),
        warning=_hex(255, 193, 7),
        merged=_DARK_AUTO_ACCEPT,
        claude=_CLAUDE_ORANGE,
        claude_shimmer=_hex(235, 159, 127),
        claude_blue_for_system_spinner=_hex(147, 165, 255),
        claude_blue_shimmer_for_system_spinner=_hex(177, 195, 255),
        bash_border=_hex(253, 93, 177),
        diff_added=_hex(20, 108, 42),
        diff_removed=_hex(61, 1, 0),
        diff_added_word=_hex(56, 166, 96),
        diff_removed_word=_hex(92, 2, 0),
        **_COMMON_DEFAULT_SUBAGENT_FIELDS,
        structured_diff=_monokai_structured_diff_palette(
            add_line_bg=_hex(2, 40, 0),
            add_word_bg=_hex(4, 71, 0),
            add_decoration=_hex(80, 200, 80),
        ),
        clawd_body=_hex(255, 158, 100),
        user_message_background_hover=_hex(70, 70, 70),
        **_COMMON_RGB_RAINBOW_FIELDS,
    )
    _LIGHT = ThemePalette(
        **_COMMON_LIGHT_LAYOUT_FIELDS,
        user_message_background=_hex(182, 182, 182),
        selection_bg=_LIGHT_SELECTION_BG,
        message_actions_background=_hex(174, 180, 190),
        bash_message_background_color=_LIGHT_BASH_BACKGROUND,
        text=_HEX_BLACK,
        inverse_text=_HEX_WHITE,
        **_COMMON_LIGHT_THEME_FIELDS,
        inactive=_hex(102, 102, 102),
        permission=_LIGHT_PERMISSION,
        auto_accept=_LIGHT_AUTO_ACCEPT,
        plan_mode=_hex(0, 102, 102),
        ide=_IDE_BLUE,
        remember=_hex(0, 0, 255),
        suggestion=_LIGHT_PERMISSION,
        success=_hex(44, 122, 57),
        error=_hex(171, 43, 63),
        warning=_hex(150, 108, 30),
        merged=_LIGHT_AUTO_ACCEPT,
        claude=_CLAUDE_ORANGE,
        claude_shimmer=_hex(245, 149, 117),
        claude_blue_for_system_spinner=_LIGHT_PERMISSION,
        claude_blue_shimmer_for_system_spinner=_hex(117, 135, 255),
        bash_border=_hex(255, 0, 135),
        diff_added=_hex(220, 255, 220),
        diff_removed=_hex(255, 220, 220),
        diff_added_word=_hex(178, 255, 178),
        diff_removed_word=_hex(255, 199, 199),
        **_COMMON_DEFAULT_SUBAGENT_FIELDS,
        structured_diff=_github_structured_diff_palette(
            add_line_bg=_hex(220, 255, 220),
            add_word_bg=_hex(178, 255, 178),
            add_decoration=_hex(36, 138, 61),
        ),
        clawd_body=_hex(255, 107, 129),
        user_message_background_hover=_hex(194, 194, 194),
        **_COMMON_RGB_RAINBOW_FIELDS,
    )
    _DARK_DALTONIZED = ThemePalette(
        **_COMMON_DARK_LAYOUT_FIELDS,
        **_COMMON_DARK_CHAT_SURFACE_FIELDS,
        user_message_background=_hex(55, 55, 55),
        text=_HEX_WHITE,
        inverse_text=_HEX_BLACK,
        **_COMMON_DARK_THEME_FIELDS,
        inactive=_DARK_INACTIVE,
        permission=_DARK_DALTONIZED_PERMISSION,
        auto_accept=_DARK_AUTO_ACCEPT,
        plan_mode=_hex(102, 153, 153),
        ide=_IDE_BLUE,
        remember=_DARK_DALTONIZED_PERMISSION,
        suggestion=_DARK_DALTONIZED_PERMISSION,
        success=_DARK_DALTONIZED_BLUE,
        error=_DARK_DALTONIZED_RED,
        warning=_DARK_DALTONIZED_WARNING,
        merged=_DARK_AUTO_ACCEPT,
        claude=_DALTONIZED_CLAUDE_ORANGE,
        claude_shimmer=_DALTONIZED_CLAUDE_SHIMMER,
        claude_blue_for_system_spinner=_DARK_DALTONIZED_PERMISSION,
        claude_blue_shimmer_for_system_spinner=_DARK_DALTONIZED_BLUE_SHIMMER,
        bash_border=_DARK_DALTONIZED_BLUE,
        diff_added=_hex(0, 31, 122),
        diff_removed=_hex(102, 0, 0),
        diff_added_word=_hex(0, 87, 216),
        diff_removed_word=_hex(179, 0, 0),
        structured_diff=_monokai_structured_diff_palette(
            add_line_bg=_hex(0, 27, 41),
            add_word_bg=_hex(0, 48, 71),
            add_decoration=_hex(81, 160, 200),
        ),
        red_for_subagents_only=_DARK_DALTONIZED_RED,
        blue_for_subagents_only=_hex(102, 178, 255),
        green_for_subagents_only=_hex(102, 255, 102),
        yellow_for_subagents_only=_hex(255, 255, 102),
        purple_for_subagents_only=_hex(178, 102, 255),
        orange_for_subagents_only=_hex(255, 178, 102),
        pink_for_subagents_only=_hex(255, 153, 204),
        cyan_for_subagents_only=_hex(102, 204, 204),
        clawd_body=_hex(54, 215, 183),
        user_message_background_hover=_hex(70, 70, 70),
        **_COMMON_RGB_RAINBOW_FIELDS,
    )
    _LIGHT_DALTONIZED = ThemePalette(
        **_COMMON_LIGHT_LAYOUT_FIELDS,
        user_message_background=_hex(182, 182, 182),
        selection_bg=_LIGHT_SELECTION_BG,
        message_actions_background=_hex(174, 180, 190),
        bash_message_background_color=_LIGHT_BASH_BACKGROUND,
        text=_HEX_BLACK,
        inverse_text=_HEX_WHITE,
        **_COMMON_LIGHT_THEME_FIELDS,
        inactive=_hex(102, 102, 102),
        permission=_LIGHT_DALTONIZED_PERMISSION,
        auto_accept=_LIGHT_AUTO_ACCEPT,
        plan_mode=_hex(51, 102, 102),
        ide=_IDE_BLUE,
        remember=_LIGHT_DALTONIZED_PERMISSION,
        suggestion=_LIGHT_DALTONIZED_PERMISSION,
        success=_hex(0, 102, 153),
        error=_LIGHT_DALTONIZED_RED,
        warning=_hex(255, 153, 0),
        merged=_LIGHT_AUTO_ACCEPT,
        claude=_DALTONIZED_CLAUDE_ORANGE,
        claude_shimmer=_DALTONIZED_CLAUDE_SHIMMER,
        claude_blue_for_system_spinner=_LIGHT_DALTONIZED_PERMISSION,
        claude_blue_shimmer_for_system_spinner=_LIGHT_DALTONIZED_BLUE_SHIMMER,
        bash_border=_LIGHT_DALTONIZED_BLUE,
        diff_added=_hex(219, 237, 255),
        diff_removed=_hex(255, 220, 220),
        diff_added_word=_hex(179, 217, 255),
        diff_removed_word=_hex(255, 199, 199),
        structured_diff=_github_structured_diff_palette(
            add_line_bg=_hex(219, 237, 255),
            add_word_bg=_hex(179, 217, 255),
            add_decoration=_hex(36, 87, 138),
        ),
        red_for_subagents_only=_LIGHT_DALTONIZED_RED,
        blue_for_subagents_only=_LIGHT_DALTONIZED_BLUE,
        green_for_subagents_only=_hex(0, 204, 0),
        yellow_for_subagents_only=_DARK_DALTONIZED_WARNING,
        purple_for_subagents_only=_hex(128, 0, 128),
        orange_for_subagents_only=_hex(255, 128, 0),
        pink_for_subagents_only=_hex(255, 102, 178),
        cyan_for_subagents_only=_hex(0, 178, 178),
        clawd_body=_hex(0, 196, 255),
        user_message_background_hover=_hex(194, 194, 194),
        **_COMMON_RGB_RAINBOW_FIELDS,
    )
    _DARK_ANSI = ThemePalette(
        **_COMMON_DARK_LAYOUT_FIELDS,
        user_message_background="ansibrightblack",
        selection_bg="ansiblue",
        message_actions_background="ansibrightblack",
        bash_message_background_color="ansiblack",
        text=_HEX_WHITE,
        inverse_text="ansiblack",
        inactive="ansiwhite",
        subtle="ansiwhite",
        permission="ansibrightblue",
        auto_accept="ansibrightmagenta",
        plan_mode="ansibrightcyan",
        ide="ansiblue",
        remember="ansibrightblue",
        background="ansibrightcyan",
        suggestion="ansibrightblue",
        success="ansibrightgreen",
        error="ansibrightred",
        warning="ansibrightyellow",
        merged="ansibrightmagenta",
        fast_mode="ansibrightred",
        claude="ansibrightred",
        claude_shimmer="ansibrightyellow",
        claude_blue_for_system_spinner="ansibrightblue",
        claude_blue_shimmer_for_system_spinner="ansibrightblue",
        prompt_border="ansiwhite",
        bash_border="ansibrightmagenta",
        diff_added="ansigreen",
        diff_removed="ansired",
        diff_added_word="ansibrightgreen",
        diff_removed_word="ansibrightred",
        memory_background_color="ansibrightblack",
        structured_diff=_ansi_structured_diff_palette(),
        red_for_subagents_only="ansibrightred",
        blue_for_subagents_only="ansibrightblue",
        green_for_subagents_only="ansibrightgreen",
        yellow_for_subagents_only="ansibrightyellow",
        purple_for_subagents_only="ansibrightmagenta",
        orange_for_subagents_only="ansibrightred",
        pink_for_subagents_only="ansibrightmagenta",
        cyan_for_subagents_only="ansibrightcyan",
        clawd_body="ansibrightyellow",
        user_message_background_hover="ansiwhite",
        **_COMMON_ANSI_RAINBOW_FIELDS,
    )
    _LIGHT_ANSI = ThemePalette(
        **_COMMON_LIGHT_LAYOUT_FIELDS,
        user_message_background=_hex(182, 182, 182),
        selection_bg="ansicyan",
        message_actions_background=_hex(174, 180, 190),
        bash_message_background_color=_hex(220, 220, 220),
        text="ansiblack",
        inverse_text="ansiwhite",
        inactive="ansibrightblack",
        subtle="ansibrightblack",
        permission="ansiblue",
        auto_accept="ansimagenta",
        plan_mode="ansicyan",
        ide="ansibrightblue",
        remember="ansiblue",
        background="ansicyan",
        suggestion="ansiblue",
        success="ansigreen",
        error="ansired",
        warning="ansiyellow",
        merged="ansimagenta",
        fast_mode="ansired",
        claude="ansibrightred",
        claude_shimmer="ansibrightyellow",
        claude_blue_for_system_spinner="ansiblue",
        claude_blue_shimmer_for_system_spinner="ansibrightblue",
        prompt_border=_LIGHT_PROMPT_BORDER,
        bash_border="ansimagenta",
        diff_added="ansigreen",
        diff_removed="ansired",
        diff_added_word="ansibrightgreen",
        diff_removed_word="ansibrightred",
        memory_background_color=_hex(208, 208, 208),
        structured_diff=_ansi_structured_diff_palette(),
        red_for_subagents_only="ansired",
        blue_for_subagents_only="ansiblue",
        green_for_subagents_only="ansigreen",
        yellow_for_subagents_only="ansiyellow",
        purple_for_subagents_only="ansimagenta",
        orange_for_subagents_only="ansibrightred",
        pink_for_subagents_only="ansibrightmagenta",
        cyan_for_subagents_only="ansicyan",
        clawd_body="ansibrightcyan",
        user_message_background_hover=_hex(194, 194, 194),
        **_COMMON_ANSI_RAINBOW_FIELDS,
    )
    _PALETTES: dict[ThemeName, ThemePalette] = {
        "dark": _DARK,
        "light": _LIGHT,
        "dark-daltonized": _DARK_DALTONIZED,
        "light-daltonized": _LIGHT_DALTONIZED,
        "dark-ansi": _DARK_ANSI,
        "light-ansi": _LIGHT_ANSI,
    }
    _OPTIONS: tuple[ThemeOption, ...] = (
        ThemeOption("auto", "Auto (match terminal)", "Follow system appearance when available."),
        ThemeOption("dark", "Dark mode", "Claude Code default dark theme."),
        ThemeOption("light", "Light mode", "Claude Code light theme."),
        ThemeOption("dark-daltonized", "Dark mode (colorblind-friendly)", "Higher contrast dark palette."),
        ThemeOption("light-daltonized", "Light mode (colorblind-friendly)", "Higher contrast light palette."),
        ThemeOption("dark-ansi", "Dark mode (ANSI colors only)", "Terminal-safe high-contrast dark palette."),
        ThemeOption("light-ansi", "Light mode (ANSI colors only)", "Terminal-safe high-contrast light palette."),
    )

    @staticmethod
    def options() -> tuple[ThemeOption, ...]:
        return TuiThemeCatalog._OPTIONS

    @staticmethod
    def picker_options(setting: ThemeSetting | None = None) -> tuple[ThemeOption, ...]:
        current = setting or TuiThemeCatalog.current_setting()
        if current == "auto":
            return TuiThemeCatalog._OPTIONS
        return tuple(
            option
            for option in TuiThemeCatalog._OPTIONS
            if option.value != "auto"
        )

    @staticmethod
    def palette(setting: ThemeSetting | None = None) -> ThemePalette:
        resolved = TuiThemeCatalog.resolve(setting or TuiThemeCatalog.current_setting())
        return TuiThemeCatalog._PALETTES[resolved]

    @staticmethod
    def resolve(setting: ThemeSetting) -> ThemeName:
        if setting == "auto":
            return SystemThemeResolver.resolve_auto()
        if setting not in THEME_NAMES:
            return "dark"
        return setting

    @staticmethod
    def current_setting() -> ThemeSetting:
        try:
            return SettingsStore.current_user().common.theme
        except Exception:
            return "dark"

    @staticmethod
    def syntax_highlighting_disabled() -> bool:
        try:
            return bool(SettingsStore.current_user().common.syntax_highlighting_disabled)
        except Exception:
            return False

    @staticmethod
    def syntax_theme_name(setting: ThemeSetting | None = None) -> str:
        resolved = TuiThemeCatalog.resolve(setting or TuiThemeCatalog.current_setting())
        if resolved in {"light", "light-daltonized"}:
            return "github-light"
        if resolved == "light-ansi":
            return "ansi_light"
        if resolved == "dark-ansi":
            return "ansi_dark"
        return "monokai"

    @staticmethod
    def syntax_theme_label(setting: ThemeSetting | None = None) -> str:
        resolved = TuiThemeCatalog.resolve(setting or TuiThemeCatalog.current_setting())
        if resolved in {"light", "light-daltonized"}:
            return "GitHub"
        if resolved in {"light-ansi", "dark-ansi"}:
            return "ansi"
        return "Monokai Extended"

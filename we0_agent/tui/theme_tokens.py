from __future__ import annotations

from dataclasses import dataclass

from we0_agent.tui.theme import ThemePalette, TuiThemeCatalog

_PROMPT_TOOLKIT_TO_RICH_COLOR = {
    "ansiblack": "black",
    "ansired": "red",
    "ansigreen": "green",
    "ansiyellow": "yellow",
    "ansiblue": "blue",
    "ansimagenta": "magenta",
    "ansicyan": "cyan",
    "ansigray": "white",
    "ansiwhite": "bright_white",
    "ansibrightblack": "bright_black",
    "ansibrightred": "bright_red",
    "ansibrightgreen": "bright_green",
    "ansibrightyellow": "bright_yellow",
    "ansibrightblue": "bright_blue",
    "ansibrightmagenta": "bright_magenta",
    "ansibrightcyan": "bright_cyan",
    "ansibrightwhite": "bright_white",
}


@dataclass(frozen=True, slots=True)
class UiThemeTokens:
    text: str
    inactive: str
    subtle: str
    accent: str
    success: str
    error: str
    warning: str

    @staticmethod
    def current() -> "UiThemeTokens":
        palette = TuiThemeCatalog.palette()
        return UiThemeTokens(
            text=palette.text,
            inactive=palette.inactive,
            subtle=palette.subtle,
            accent=palette.suggestion,
            success=palette.success,
            error=palette.error,
            warning=palette.warning,
        )


def current_palette() -> ThemePalette:
    return TuiThemeCatalog.palette()


def resolve_teammate_color(color: str) -> str:
    normalized = (color or "").strip().lower()
    if not normalized:
        return ""
    palette = current_palette()
    named_colors = {
        "main": palette.team_lead,
        "team-lead": palette.team_lead,
        "red": palette.red_for_subagents_only,
        "blue": palette.blue_for_subagents_only,
        "green": palette.green_for_subagents_only,
        "yellow": palette.yellow_for_subagents_only,
        "purple": palette.purple_for_subagents_only,
        "orange": palette.orange_for_subagents_only,
        "pink": palette.pink_for_subagents_only,
        "cyan": palette.cyan_for_subagents_only,
    }
    return named_colors.get(normalized, color.strip())


def resolve_teammate_rich_color(color: str) -> str:
    resolved = resolve_teammate_color(color)
    normalized = resolved.strip().lower()
    if not normalized:
        return resolved
    return _PROMPT_TOOLKIT_TO_RICH_COLOR.get(normalized, resolved)


def style(
        role: str,
        *,
        bold: bool = False,
        italic: bool = False,
) -> str:
    tokens = UiThemeTokens.current()
    color = {
        "text": tokens.text,
        "inactive": tokens.inactive,
        "subtle": tokens.subtle,
        "accent": tokens.accent,
        "success": tokens.success,
        "error": tokens.error,
        "warning": tokens.warning,
    }.get(role, tokens.text)
    parts = [f"fg:{color}"]
    if bold:
        parts.append("bold")
    if italic:
        parts.append("italic")
    return " ".join(parts)


def rich_style(
        role: str,
        *,
        bold: bool = False,
        italic: bool = False,
) -> str:
    tokens = UiThemeTokens.current()
    color = {
        "text": tokens.text,
        "inactive": tokens.inactive,
        "subtle": tokens.subtle,
        "accent": tokens.accent,
        "success": tokens.success,
        "error": tokens.error,
        "warning": tokens.warning,
    }.get(role, tokens.text)
    parts: list[str] = []
    if bold:
        parts.append("bold")
    if italic:
        parts.append("italic")
    parts.append(color)
    return " ".join(parts)


def remap_rich_color_name(name: str) -> str:
    normalized = (name or "").strip().lower()
    palette = current_palette()
    mapping = {
        "black": palette.inverse_text,
        "bright_black": palette.subtle,
        "red": palette.error,
        "bright_red": palette.error,
        "green": palette.success,
        "bright_green": palette.success,
        "yellow": palette.warning,
        "bright_yellow": palette.warning,
        "blue": palette.suggestion,
        "bright_blue": palette.suggestion,
        "magenta": palette.suggestion,
        "bright_magenta": palette.suggestion,
        "cyan": palette.suggestion,
        "bright_cyan": palette.suggestion,
        "white": palette.text,
        "bright_white": palette.text,
        "grey70": palette.inactive,
        "grey50": palette.inactive,
    }
    return mapping.get(normalized, name)

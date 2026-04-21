from __future__ import annotations

from dataclasses import dataclass

from we0_agent.tui.theme import ThemePalette, TuiThemeCatalog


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


def remap_prompt_toolkit_style(style_text: str) -> str:
    palette = current_palette()
    replacements = {
        "fg:#ffffff": f"fg:{palette.text}",
        "fg:#f8fafc": f"fg:{palette.text}",
        "fg:#e5e7eb": f"fg:{palette.inactive}",
        "fg:#d1d5db": f"fg:{palette.inactive}",
        "fg:#cbd5e1": f"fg:{palette.inactive}",
        "fg:#9ca3af": f"fg:{palette.subtle}",
        "fg:#6b7280": f"fg:{palette.subtle}",
        "fg:#4fc3f7": f"fg:{palette.suggestion}",
        "fg:#60a5fa": f"fg:{palette.suggestion}",
        "fg:#38bdf8": f"fg:{palette.suggestion}",
        "fg:#4ade80": f"fg:{palette.success}",
        "fg:#34d399": f"fg:{palette.success}",
        "fg:#fca5a5": f"fg:{palette.error}",
        "fg:#f87171": f"fg:{palette.error}",
        "fg:#fbbf24": f"fg:{palette.warning}",
    }
    remapped = style_text
    for source, target in replacements.items():
        remapped = remapped.replace(source, target)
    remapped = remapped.replace("bold white", f"bold fg:{palette.text}")
    remapped = remapped.replace("white", f"fg:{palette.text}")
    remapped = remapped.replace("grey70", f"fg:{palette.inactive}")
    remapped = remapped.replace("grey50", f"fg:{palette.subtle}")
    return remapped


def remap_rich_color_name(name: str) -> str:
    normalized = (name or "").strip().lower()
    palette = current_palette()
    mapping = {
        "white": palette.text,
        "bright_white": palette.text,
        "grey70": palette.inactive,
        "grey50": palette.subtle,
        "bright_black": palette.subtle,
    }
    return mapping.get(normalized, name)

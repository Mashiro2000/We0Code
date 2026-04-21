from __future__ import annotations

from dataclasses import dataclass

from prompt_toolkit.formatted_text import FormattedText

from we0_agent.tui.theme import TuiThemeCatalog

DEFAULT_LOGO_LINES: tuple[str, ...] = (
    "    ██╗    ██╗███████╗ ·   ██████╗",
    "    ██║    ██║██╔════╝   ██╔^ ^ ██╗",
    "    ██║ █╗ ██║█████╗     ██║• • ██║",
    "    ██║███╗██║██╔══╝     ██║    ██║",
    "    ╚███╔███╔╝███████╗ · ╚██████╔╝",
    "     ╚══╝╚══╝ ╚══════╝    ╚═════╝",
)


@dataclass(slots=True)
class BoxModel:
    width: int
    border_char: str = "─"
    gap: int = 2

    def border(self, width: int | None = None) -> str:
        actual = self.width if width is None else width
        return self.border_char * max(actual, 1)

    def truncate(self, text: str, *, reserve: int) -> str:
        available = max(self.width - reserve, 0)
        if len(text) <= available:
            return text
        if available <= 1:
            return ""
        return text[: available - 1] + "…"


class InputFrameRenderer:
    def __init__(
            self,
            *,
            border_style: str | None = None,
            left_style: str | None = None,
            right_style: str | None = None,
    ) -> None:
        palette = TuiThemeCatalog.palette()
        self._border_style = border_style or f"fg:{palette.prompt_border}"
        self._left_style = left_style or f"fg:{palette.inactive}"
        self._right_style = right_style or f"fg:{palette.subtle}"

    def render_top_border_formatted(self, width: int) -> FormattedText:
        model = BoxModel(width=max(width, 1))
        return FormattedText([(self._border_style, model.border())])

    def render_header_line(
            self,
            *,
            width: int,
            left_text: str = "",
            right_text: str = "",
            left_style: str | None = None,
            right_style: str | None = None,
    ) -> FormattedText:
        model = BoxModel(width=max(width, 1))
        left = left_text or ""
        right = right_text or ""
        right_gap = 2 if right else 0

        if not left and not right:
            return self.render_top_border_formatted(width)

        if right and not left:
            trailing_border = min(4, max(model.width - len(right), 1))
            leading_border = max(model.width - len(right) - trailing_border, 1)
            return FormattedText([
                (self._border_style, model.border(leading_border)),
                (right_style or self._right_style, right),
                (self._border_style, model.border(trailing_border)),
            ])

        if right:
            max_left = max(model.width - len(right) - right_gap - 2, 0)
            left = model.truncate(left, reserve=model.width - max_left)
            if len(left) > max_left:
                left = left[:max_left]
        else:
            left = model.truncate(left, reserve=1)

        has_both = bool(left and right)
        sep = 1 if has_both else 0
        border_width = max(model.width - len(left) - len(right) - sep - right_gap, 1)

        fragments: list[tuple[str, str]] = []
        if left:
            fragments.append((left_style or self._left_style, left))
        if has_both:
            fragments.append(("", " "))
        fragments.append((self._border_style, model.border(border_width)))
        if right:
            if right_gap > 0:
                fragments.append(("", " " * right_gap))
            fragments.append((right_style or self._right_style, right))
        return FormattedText(fragments)

    def render_bottom_border(
            self,
            *,
            width: int,
            right_text: str,
            left_text: str = "",
            left_style: str | None = None,
            right_style: str | None = None,
    ) -> FormattedText:
        model = BoxModel(width=max(width, 1))
        right = right_text or ""
        gap = model.gap
        min_sep = 1 if left_text and right else 0

        left = model.truncate(left_text, reserve=gap + len(right) + min_sep + 1)
        max_left = max(model.width - gap - len(right) - min_sep - 1, 0)
        if len(left) > max_left:
            left = left[:max_left]

        border_width = max(model.width - gap - len(right) - len(left) - min_sep, 1)
        spacer_width = max(model.width - border_width - gap - len(right) - len(left) - min_sep, 0)

        fragments: list[tuple[str, str]] = [(self._border_style, model.border(border_width))]
        if gap > 0:
            fragments.append(("", " " * gap))
        if left:
            fragments.append((left_style or self._left_style, left))
        if min_sep > 0 or spacer_width > 0:
            fragments.append(("", " " * (spacer_width + min_sep)))
        if right:
            fragments.append((right_style or self._right_style, right))
        return FormattedText(fragments)

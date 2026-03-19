from __future__ import annotations

from dataclasses import dataclass

from prompt_toolkit.formatted_text import FormattedText
from rich import box
from rich.align import Align
from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

DEFAULT_LOGO_LINES: tuple[str, ...] = (
    "               ▐▛███▜▌",
    "              ▝▜█████▛▘",
    "                ▘▘ ▝▝",
)


def render_brand_mark(*, accent_color: str = "light_pink1") -> Text:
    return Text("\n".join(DEFAULT_LOGO_LINES), style=f"bold {accent_color}")


@dataclass(slots=True)
class BoxModel:
    """Terminal box sizing model (width + border + gap)."""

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
    """Render input frame as a box: top border + prompt row + bottom border."""

    def __init__(
            self,
            *,
            border_style: str = "fg:#4a4a4a",
            left_style: str = "fg:#8d8d8d",
            right_style: str = "fg:#6f6f6f",
    ) -> None:
        self._border_style = border_style
        self._left_style = left_style
        self._right_style = right_style

    def render_top_border(self, width: int) -> Text:
        model = BoxModel(width=max(width, 1))
        return Text(model.border(), style="grey35")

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
        left = (left_text or "").strip()
        right = (right_text or "").strip()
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

        # Right side keeps full fidelity; left side is truncated first.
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

        # Keep enough room for right text; let border shrink when left text exists.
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


@dataclass(slots=True)
class WelcomeCardModel:
    app_name: str
    model_name: str
    cwd: str
    log_path: str
    tips_title: str
    tips_body: str


class WelcomeCardRenderer:
    def __init__(
            self,
            *,
            brand_color: str = "deep_pink4",
            accent_color: str = "light_pink1",
            logo_lines: tuple[str, ...] = DEFAULT_LOGO_LINES,
    ) -> None:
        self._brand_color = brand_color
        self._accent_color = accent_color
        self._logo_lines = logo_lines

    @staticmethod
    def _clamp(value: int, lower: int, upper: int) -> int:
        if lower > upper:
            lower = upper
        return max(lower, min(value, upper))

    def _preferred_panel_width(self, model: WelcomeCardModel, *, terminal_width: int) -> int:
        left_candidates = [
            len("Hello User!"),
            *(len(line) for line in self._logo_lines),
            min(len(model.cwd), 56),
            min(len(model.log_path), 56),
        ]
        right_candidates = [
            len(model.tips_title),
            min(len(model.tips_body), 38),
        ]

        left_width = self._clamp(max(left_candidates, default=0), 34, 60)
        right_width = self._clamp(max(right_candidates, default=0), 24, 38)
        preferred = left_width + right_width + 10

        available = max(terminal_width - 2, 1)
        upper = max(min(116, available), 56)
        lower = min(76, upper)
        return self._clamp(preferred, lower, upper)

    def render(self, model: WelcomeCardModel, *, terminal_width: int) -> Panel:
        left_group = Group(
            Text("Hello User!", style="bold white"),
            Text(""),
            Text("\n".join(self._logo_lines), style=f"bold {self._accent_color}"),
            Text(""),
            Text(model.cwd, style="grey70", overflow="fold", no_wrap=False),
            Text(model.log_path, style="grey58", overflow="fold", no_wrap=False),
        )

        right_group: RenderableType = Group(
            Text(model.tips_title, style=f"bold {self._accent_color}"),
            Text(model.tips_body, style="white"),
        )

        layout = Table.grid(expand=True, padding=(0, 1))
        layout.add_column(ratio=8)
        layout.add_column(width=1)
        layout.add_column(ratio=4)
        layout.add_row(
            Align.left(left_group, vertical="middle"),
            Text("│", style=self._brand_color),
            right_group,
        )

        panel_width = self._preferred_panel_width(model, terminal_width=terminal_width)
        title = f"[{self._accent_color} bold]{model.app_name} CLI[/{self._accent_color} bold]"
        return Panel(
            layout,
            box=box.ROUNDED,
            border_style=f"bold {self._brand_color}",
            title=title,
            title_align="left",
            width=panel_width,
            padding=(1, 1),
        )

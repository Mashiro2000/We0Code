from __future__ import annotations

from collections.abc import Callable

from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.layout.containers import AnyContainer, HSplit, VSplit, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.styles import Style

from we0_agent.tui.theme import TuiThemeCatalog
from prompt_toolkit.widgets import TextArea

from we0_agent.tui.components.chrome import render_screen_header

FormattedTextProvider = Callable[[], FormattedText | list[tuple[str, str]]]


class StandaloneChrome:
    @staticmethod
    def build_shell(
            *,
            title: str,
            meta: str,
            focus_label: str,
            body: AnyContainer,
            footer: FormattedTextProvider,
            status: str = "",
    ) -> HSplit:
        return HSplit(
            [
                Window(
                    content=FormattedTextControl(
                        lambda: render_screen_header(
                            title=title,
                            meta=meta,
                            focus_label=focus_label,
                            status=status,
                        )
                    ),
                    height=1,
                    dont_extend_height=True,
                    style="class:header",
                ),
                body,
                Window(
                    content=FormattedTextControl(footer),
                    height=1,
                    dont_extend_height=True,
                    style="class:footer",
                ),
            ],
            style="class:standalone",
        )

    @staticmethod
    def divider(*, style: str = "class:standalone.divider") -> Window:
        return Window(height=1, char="─", dont_extend_height=True, style=style)

    @staticmethod
    def build_panel(
            *,
            title: str | FormattedTextProvider,
            body: AnyContainer,
            style: str = "class:panel",
            title_style: str = "class:subheader",
    ) -> HSplit:
        provider: FormattedTextProvider
        if isinstance(title, str):
            provider = lambda: [(title_style, f" {title} ")]
        else:
            provider = title
        return HSplit(
            [
                Window(
                    content=FormattedTextControl(provider),
                    height=1,
                    dont_extend_height=True,
                    style=title_style,
                ),
                body,
            ],
            style=style,
        )

    @staticmethod
    def build_search_box(text_area: TextArea, *, width: int = 42) -> VSplit:
        return VSplit(
            [
                Window(
                    content=FormattedTextControl(
                        [("class:standalone.search.icon", " ⌕ ")]
                    ),
                    width=3,
                    dont_extend_width=True,
                    dont_extend_height=True,
                    style="class:standalone.search.body",
                ),
                text_area,
            ],
            width=Dimension(min=24, preferred=width, max=width + 10),
            height=1,
            style="class:standalone.search.body",
        )


class StandaloneStyleFactory:
    @staticmethod
    def _strip_background_tokens(style_text: str) -> str:
        return " ".join(
            token
            for token in style_text.split()
            if not token.startswith("bg:")
        )

    @staticmethod
    def build() -> Style:
        palette = TuiThemeCatalog.palette()
        style_rules = {
            "": f"{palette.text} bg:{palette.surface_bg}",
            "header": f"bg:{palette.header_bg} {palette.text}",
            "header.brand": f"bg:{palette.header_bg} {palette.text} bold",
            "header.status": f"bg:{palette.header_bg} {palette.warning} bold",
            "header.meta": f"bg:{palette.header_bg} {palette.inactive}",
            "header.focus": f"bg:{palette.header_bg} {palette.suggestion}",
            "panel": f"bg:{palette.transcript_bg} {palette.text}",
            "panel.alt": f"bg:{palette.surface_bg} {palette.text}",
            "subheader": f"bg:{palette.header_bg} {palette.inactive}",
            "footer": f"bg:{palette.surface_bg} {palette.inactive}",
            "footer.badge.mode": f"bg:{palette.surface_bg} {palette.text} bold",
            "footer.text": f"bg:{palette.surface_bg} {palette.text}",
            "footer.meta": f"bg:{palette.surface_bg} {palette.warning} bold",
            "footer.separator": f"bg:{palette.surface_bg} {palette.subtle}",
            "footer.hint": f"bg:{palette.surface_bg} {palette.inactive}",
            "standalone": f"bg:{palette.surface_bg} {palette.text}",
            "standalone.divider": f"bg:{palette.surface_bg} {palette.suggestion}",
            "standalone.divider.vertical": f"bg:{palette.surface_bg} {palette.suggestion}",
            "standalone.title": f"bg:{palette.transcript_bg} {palette.text} bold",
            "standalone.meta": f"bg:{palette.transcript_bg} {palette.inactive}",
            "standalone.empty": f"bg:{palette.transcript_bg} {palette.subtle}",
            "standalone.search.icon": f"bg:{palette.transcript_bg} {palette.suggestion} bold",
            "standalone.search.body": f"bg:{palette.transcript_bg} {palette.text}",
            "resume.row.marker": f"bg:{palette.transcript_bg} {palette.inactive}",
            "resume.row.marker.selected": f"bg:{palette.transcript_bg} {palette.suggestion} bold",
            "resume.row.title": f"bg:{palette.transcript_bg} {palette.text}",
            "resume.row.title.selected": f"bg:{palette.transcript_bg} {palette.suggestion} bold",
            "resume.row.meta": f"bg:{palette.transcript_bg} {palette.inactive}",
            "resume.row.meta.selected": f"bg:{palette.transcript_bg} {palette.inactive}",
            "resume.preview.title": f"bg:{palette.surface_bg} {palette.text} bold",
            "resume.preview.meta": f"bg:{palette.surface_bg} {palette.inactive}",
            "resume.preview.key": f"bg:{palette.surface_bg} {palette.subtle}",
            "resume.preview.value": f"bg:{palette.surface_bg} {palette.text}",
            "resume.preview.accent": f"bg:{palette.surface_bg} {palette.suggestion}",
            "doctor.section": f"bg:{palette.transcript_bg} {palette.text} bold",
            "doctor.item.key": f"bg:{palette.transcript_bg} {palette.subtle}",
            "doctor.item.value": f"bg:{palette.transcript_bg} {palette.text}",
            "doctor.item.meta": f"bg:{palette.transcript_bg} {palette.inactive}",
            "doctor.item.warning": f"bg:{palette.transcript_bg} {palette.warning}",
            "doctor.item.error": f"bg:{palette.transcript_bg} {palette.error}",
        }
        style_rules = {
            key: StandaloneStyleFactory._strip_background_tokens(value)
            for key, value in style_rules.items()
        }
        return Style.from_dict(style_rules)

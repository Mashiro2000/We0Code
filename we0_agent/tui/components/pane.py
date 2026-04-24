from __future__ import annotations

from collections.abc import Callable

from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.layout.containers import AnyContainer, HSplit, VSplit, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension


FormattedTextLike = str | FormattedText | list[tuple[str, str]]
PaneTitleProvider = Callable[[], FormattedTextLike]


class PaneChrome:
    _DEFAULT_MODAL_MIN_HEIGHT = 10
    _DEFAULT_MODAL_PREFERRED_HEIGHT = 20
    _DEFAULT_MODAL_SIDE_PADDING = 0

    @staticmethod
    def modal_shell(
            body: AnyContainer,
            *,
            min_height: int | None = None,
            max_height: int | None = None,
            preferred_height: int | None = None,
            width: int | None = None,
            top_divider: str | PaneTitleProvider | None = None,
            top_divider_style: str = "class:overlay.divider",
            show_top_divider: bool = True,
    ) -> HSplit:
        default_min_height = max(min_height or PaneChrome._DEFAULT_MODAL_MIN_HEIGHT, 1)
        default_preferred_height = (
            preferred_height
            if preferred_height is not None
            else PaneChrome._DEFAULT_MODAL_PREFERRED_HEIGHT
        )
        if max_height is not None:
            # Small terminals can offer fewer rows than the default modal minimum.
            # Clamp the modal Dimension so layout construction never raises max < min.
            clamped_max_height = max(max_height, 1)
            clamped_min_height = min(
                default_min_height,
                clamped_max_height,
            )
            clamped_preferred_height = min(
                max(default_preferred_height, clamped_min_height),
                clamped_max_height,
            )
            shell_height = Dimension(
                min=clamped_min_height,
                preferred=clamped_preferred_height,
                max=clamped_max_height,
            )
        else:
            shell_height = Dimension(
                min=default_min_height,
                preferred=max(
                    default_preferred_height,
                    default_min_height,
                ),
            )
        divider_provider: PaneTitleProvider | None = None
        if isinstance(top_divider, str):
            divider_provider = lambda: top_divider
        elif top_divider is not None:
            divider_provider = top_divider
        if width is not None:
            centered_body: AnyContainer = VSplit(
                [
                    Window(
                        width=Dimension(weight=1),
                        char=" ",
                        style="class:overlay.modal",
                    ),
                    Window(
                        width=PaneChrome._DEFAULT_MODAL_SIDE_PADDING,
                        char=" ",
                        dont_extend_width=True,
                        style="class:overlay.modal",
                    ),
                    HSplit(
                        [body],
                        width=width,
                        style="class:overlay.modal",
                    ),
                    Window(
                        width=PaneChrome._DEFAULT_MODAL_SIDE_PADDING,
                        char=" ",
                        dont_extend_width=True,
                        style="class:overlay.modal",
                    ),
                    Window(
                        width=Dimension(weight=1),
                        char=" ",
                        style="class:overlay.modal",
                    ),
                ],
                style="class:overlay.modal",
            )
        else:
            centered_body = VSplit(
                [
                    Window(
                        width=PaneChrome._DEFAULT_MODAL_SIDE_PADDING,
                        char=" ",
                        dont_extend_width=True,
                        style="class:overlay.modal",
                    ),
                    body,
                    Window(
                        width=PaneChrome._DEFAULT_MODAL_SIDE_PADDING,
                        char=" ",
                        dont_extend_width=True,
                        style="class:overlay.modal",
                    ),
                ],
                style="class:overlay.modal",
            )
        children: list[AnyContainer] = [
            Window(
                height=1,
                char=" ",
                dont_extend_height=True,
                style="class:overlay.modal",
            ),
        ]
        if show_top_divider:
            children.append(
                Window(
                    content=FormattedTextControl(divider_provider),
                    height=1,
                    dont_extend_height=True,
                    style=top_divider_style,
                ) if divider_provider is not None else Window(
                    height=1,
                    char="▔",
                    dont_extend_height=True,
                    style="class:overlay.divider",
                )
            )
        children.extend(
            [
                centered_body,
                Window(
                    height=Dimension(weight=1),
                    char=" ",
                    style="class:overlay.modal",
                ),
            ]
        )
        return HSplit(
            children,
            height=shell_height,
            style="class:overlay.modal",
        )

    @staticmethod
    def section(
            *,
            title: str | PaneTitleProvider,
            body: AnyContainer,
            width: int | None = None,
            padding: int = 1,
            style: str = "class:overlay.pane",
    ) -> HSplit:
        provider: PaneTitleProvider
        if isinstance(title, str):
            provider = lambda: title
        else:
            provider = title
        wrapped_body = PaneChrome.padded(body, padding=padding, style=style) if padding > 0 else body
        return HSplit(
            [
                Window(
                    height=1,
                    char="─",
                    dont_extend_height=True,
                    style="class:overlay.pane_divider",
                ),
                Window(
                    content=FormattedTextControl(provider),
                    height=1,
                    dont_extend_height=True,
                    style="class:overlay.pane_title",
                ),
                wrapped_body,
            ],
            width=width,
            style=style,
        )

    @staticmethod
    def padded(
            body: AnyContainer,
            *,
            padding: int = 1,
            style: str = "class:overlay.pane",
    ) -> VSplit:
        return VSplit(
            [
                Window(
                    width=padding,
                    char=" ",
                    dont_extend_width=True,
                    style=style,
                ),
                body,
                Window(
                    width=padding,
                    char=" ",
                    dont_extend_width=True,
                    style=style,
                ),
            ],
            style=style,
        )

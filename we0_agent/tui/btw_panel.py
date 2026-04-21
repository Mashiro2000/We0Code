from __future__ import annotations

import time
from enum import Enum, auto

from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.utils import get_cwidth


class BtwPanelState(Enum):
    CLOSED = auto()
    ANSWERING = auto()
    ANSWERED = auto()


class BtwPanelRenderer:
    _ANSWERING_HINT = "Esc cancel"
    _DISMISS_HINT = "Enter/Esc close"
    _NO_RESPONSE_TEXT = "(no response)"
    _TITLE_PREFIX = "/btw "
    _TITLE_WIDTH_RESERVE = 1
    _WRAP_ELLIPSIS = "..."
    _MAX_PREFERRED_HEIGHT = 18
    _MIN_HEIGHT = 8
    _ANSWERING_HEIGHT = 8

    @staticmethod
    def preferred_height(panel: BtwPanel, *, width: int, max_height: int) -> int:
        clamped_max_height = max(max_height, BtwPanelRenderer._MIN_HEIGHT)
        if panel.is_answering:
            return min(clamped_max_height, BtwPanelRenderer._ANSWERING_HEIGHT)
        body_height = len(
            BtwPanelRenderer._wrapped_answer_lines(
                panel.answer_text,
                width=BtwPanelRenderer._content_width(width),
            )
        )
        preferred_height = body_height + 4
        return max(
            BtwPanelRenderer._MIN_HEIGHT,
            min(preferred_height, clamped_max_height, BtwPanelRenderer._MAX_PREFERRED_HEIGHT),
        )

    @staticmethod
    def render(panel: BtwPanel, *, width: int, height: int) -> FormattedText:
        lines: list[list[tuple[str, str]]] = []
        lines.append([("class:btw.divider", "─" * max(width, 1))])
        title_question = BtwPanelRenderer._truncate_text(
            panel.question_text,
            width=max(width - get_cwidth(BtwPanelRenderer._TITLE_PREFIX) - 1, 8),
        )
        lines.append(
            [
                ("class:btw.title.command", "/btw"),
                ("class:btw.title.question", f" {title_question}" if title_question else ""),
            ]
        )
        lines.append([])
        body_slots = max(height - 3, 1)
        if panel.is_answering:
            lines.extend(BtwPanelRenderer._answering_lines(panel, slots=body_slots))
        else:
            lines.extend(
                BtwPanelRenderer._answered_lines(
                    panel,
                    width=width,
                    height=height,
                    slots=body_slots,
                )
            )
        return BtwPanelRenderer._fragments(lines)

    @staticmethod
    def viewport_height(height: int) -> int:
        return max(height - 3, 1)

    @staticmethod
    def _answering_lines(panel: BtwPanel, *, slots: int) -> list[list[tuple[str, str]]]:
        body: list[list[tuple[str, str]]] = []
        if slots <= 1:
            return [[("class:btw.hint", BtwPanelRenderer._ANSWERING_HINT)]]
        body.append(
            [
                (
                    "class:btw.spinner",
                    f"  {panel.spinner_frame} Answering side question...",
                )
            ]
        )
        for _ in range(max(slots - 2, 0)):
            body.append([])
        body.append([("class:btw.hint", f"  {BtwPanelRenderer._ANSWERING_HINT}")])
        return body

    @staticmethod
    def _answered_lines(
        panel: BtwPanel,
        *,
        width: int,
        height: int,
        slots: int,
    ) -> list[list[tuple[str, str]]]:
        wrapped_lines = BtwPanelRenderer._wrapped_answer_lines(
            panel.answer_text,
            width=BtwPanelRenderer._content_width(width),
        )
        viewport_height = max(slots - 1, 1)
        max_offset = max(len(wrapped_lines) - viewport_height, 0)
        panel.clamp_scroll(max_offset=max_offset)
        visible_lines = wrapped_lines[
            panel.scroll_offset:panel.scroll_offset + viewport_height
        ]
        body: list[list[tuple[str, str]]] = [
            [(BtwPanelRenderer._answer_style(panel), f"  {line}")]
            for line in visible_lines
        ]
        while len(body) < viewport_height:
            body.append([])
        body.append([("class:btw.hint", f"  {BtwPanelRenderer._dismiss_text(panel, viewport_height, len(wrapped_lines))}")])
        _ = height
        return body

    @staticmethod
    def _dismiss_text(panel: BtwPanel, viewport_height: int, total_lines: int) -> str:
        if total_lines <= viewport_height:
            return BtwPanelRenderer._DISMISS_HINT
        start = panel.scroll_offset + 1
        end = min(panel.scroll_offset + viewport_height, total_lines)
        return f"Up/Down {start}-{end}/{total_lines}  {BtwPanelRenderer._DISMISS_HINT}"

    @staticmethod
    def _answer_style(panel: BtwPanel) -> str:
        if panel.is_error:
            return "class:btw.error"
        return "class:btw.answer"

    @staticmethod
    def _content_width(width: int) -> int:
        return max(width - 2, 8)

    @staticmethod
    def _wrapped_answer_lines(text: str, *, width: int) -> list[str]:
        normalized_text = text.strip() or BtwPanelRenderer._NO_RESPONSE_TEXT
        wrapped_lines: list[str] = []
        for raw_line in normalized_text.splitlines() or [normalized_text]:
            if not raw_line:
                wrapped_lines.append("")
                continue
            wrapped_lines.extend(BtwPanelRenderer._wrap_text(raw_line, width=width))
        return wrapped_lines or [BtwPanelRenderer._NO_RESPONSE_TEXT]

    @staticmethod
    def _wrap_text(text: str, *, width: int) -> list[str]:
        if width <= 0:
            return [text]
        wrapped: list[str] = []
        current = ""
        for character in text:
            char_width = max(get_cwidth(character), 0)
            next_width = get_cwidth(current) + char_width
            if current and next_width > width:
                wrapped.append(current)
                current = character
                continue
            current += character
        if current or not wrapped:
            wrapped.append(current)
        return wrapped

    @staticmethod
    def _truncate_text(text: str, *, width: int) -> str:
        clean_text = " ".join(text.split())
        if get_cwidth(clean_text) <= width:
            return clean_text
        if width <= get_cwidth(BtwPanelRenderer._WRAP_ELLIPSIS):
            return BtwPanelRenderer._WRAP_ELLIPSIS[:width]
        current = ""
        for character in clean_text:
            next_text = current + character
            if (
                get_cwidth(next_text)
                + get_cwidth(BtwPanelRenderer._WRAP_ELLIPSIS)
                > width
            ):
                break
            current = next_text
        return f"{current}{BtwPanelRenderer._WRAP_ELLIPSIS}"

    @staticmethod
    def _fragments(lines: list[list[tuple[str, str]]]) -> FormattedText:
        fragments: list[tuple[str, str]] = []
        for index, line in enumerate(lines):
            fragments.extend(line)
            if index != len(lines) - 1:
                fragments.append(("", "\n"))
        return FormattedText(fragments)


class BtwPanel:
    def __init__(self, *, spinner_frames: tuple[str, ...]) -> None:
        self._spinner_frames = spinner_frames or ("*",)
        self._question_text = ""
        self._answer_text = ""
        self._error = False
        self._state = BtwPanelState.CLOSED
        self._opened_at = 0.0
        self._scroll_offset = 0

    @property
    def is_open(self) -> bool:
        return self._state != BtwPanelState.CLOSED

    @property
    def is_answering(self) -> bool:
        return self._state == BtwPanelState.ANSWERING

    @property
    def is_answered(self) -> bool:
        return self._state == BtwPanelState.ANSWERED

    @property
    def is_error(self) -> bool:
        return self._error

    @property
    def question_text(self) -> str:
        return self._question_text

    @property
    def answer_text(self) -> str:
        return self._answer_text

    @property
    def scroll_offset(self) -> int:
        return self._scroll_offset

    @property
    def spinner_frame(self) -> str:
        elapsed = max(time.monotonic() - self._opened_at, 0.0)
        index = int(elapsed * 8) % len(self._spinner_frames)
        return self._spinner_frames[index]

    def open(self, question: str) -> None:
        self._question_text = question.strip()
        self._answer_text = ""
        self._error = False
        self._state = BtwPanelState.ANSWERING
        self._opened_at = time.monotonic()
        self._scroll_offset = 0

    def close(self) -> None:
        self._state = BtwPanelState.CLOSED
        self._question_text = ""
        self._answer_text = ""
        self._error = False
        self._scroll_offset = 0

    def finish_answer(self, answer: str) -> None:
        self._answer_text = answer.strip()
        self._error = False
        self._state = BtwPanelState.ANSWERED
        self._scroll_offset = 0

    def finish_error(self, message: str) -> None:
        self._answer_text = message.strip()
        self._error = True
        self._state = BtwPanelState.ANSWERED
        self._scroll_offset = 0

    def preferred_height(self, *, width: int, max_height: int) -> int:
        return BtwPanelRenderer.preferred_height(self, width=width, max_height=max_height)

    def move(self, delta: int, *, width: int, height: int) -> bool:
        if not self.is_answered:
            return False
        wrapped_lines = BtwPanelRenderer._wrapped_answer_lines(
            self._answer_text,
            width=BtwPanelRenderer._content_width(width),
        )
        viewport_height = max(BtwPanelRenderer.viewport_height(height) - 1, 1)
        max_offset = max(len(wrapped_lines) - viewport_height, 0)
        next_offset = min(max(self._scroll_offset + delta, 0), max_offset)
        changed = next_offset != self._scroll_offset
        self._scroll_offset = next_offset
        return changed

    def clamp_scroll(self, *, max_offset: int) -> None:
        self._scroll_offset = min(max(self._scroll_offset, 0), max_offset)

    def render(self, *, width: int, height: int) -> FormattedText:
        return BtwPanelRenderer.render(self, width=width, height=height)

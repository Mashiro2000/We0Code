from __future__ import annotations

from typing import Callable, Literal, TypeVar

T = TypeVar("T")
ViewportMarker = Literal["up", "down"]


class ViewportLineScroller:
    @staticmethod
    def scroll(
            lines: list[T],
            *,
            max_lines: int,
            focus_line: int | None,
            pinned_top_line_count: int = 0,
            hidden_above: bool = False,
            hidden_below: bool = False,
            marker_factory: Callable[[ViewportMarker, bool], T] | None = None,
    ) -> list[T]:
        effective_pinned_top_line_count = min(
            max(pinned_top_line_count, 0),
            max(max_lines - 1, 0),
        )

        if 0 < effective_pinned_top_line_count < max_lines:
            pinned = lines[:effective_pinned_top_line_count]
            body_lines = lines[effective_pinned_top_line_count:]
            if not body_lines:
                return pinned[:max_lines]
            body_window = max_lines - effective_pinned_top_line_count
            body_focus = None
            if focus_line is not None and focus_line >= effective_pinned_top_line_count:
                body_focus = focus_line - effective_pinned_top_line_count
            body_visible = ViewportLineScroller.scroll(
                body_lines,
                max_lines=body_window,
                focus_line=body_focus,
                hidden_above=hidden_above,
                hidden_below=hidden_below,
                pinned_top_line_count=0,
                marker_factory=marker_factory,
            )
            return list(pinned) + body_visible

        overflow_above = hidden_above
        overflow_below = hidden_below
        can_scroll_locally = len(lines) > max_lines
        reserve_marker_slots = (
            marker_factory is not None
            and max_lines >= 3
            and (overflow_above or overflow_below or can_scroll_locally)
        )
        reserved_marker_count = 2 if reserve_marker_slots else 0
        content_window = max(max_lines - reserved_marker_count, 1)

        if len(lines) <= content_window:
            start = 0
            end = len(lines)
        else:
            target = 0 if focus_line is None else max(0, min(focus_line, len(lines) - 1))
            start = max(0, min(target - content_window // 2, len(lines) - content_window))
            end = start + content_window

        return ViewportLineScroller._decorate_visible_lines(
            list(lines[start:end]),
            max_lines=max_lines,
            show_up=overflow_above or start > 0,
            show_down=overflow_below or end < len(lines),
            marker_factory=marker_factory,
            reserve_up_slot=reserve_marker_slots,
            reserve_down_slot=reserve_marker_slots,
        )

    @staticmethod
    def _decorate_visible_lines(
            visible: list[T],
            *,
            max_lines: int,
            show_up: bool,
            show_down: bool,
            marker_factory: Callable[[ViewportMarker, bool], T] | None,
            reserve_up_slot: bool = False,
            reserve_down_slot: bool = False,
    ) -> list[T]:
        if not visible or marker_factory is None:
            return visible[:max_lines]

        if reserve_up_slot or reserve_down_slot:
            output: list[T] = []
            if reserve_up_slot:
                output.append(marker_factory("up", show_up))
            output.extend(visible)
            if reserve_down_slot:
                output.append(marker_factory("down", show_down))
            return output[:max_lines]

        if show_up:
            marker = marker_factory("up", True)
            if len(visible) < max_lines:
                visible.insert(0, marker)
            else:
                visible[0] = marker

        if show_down:
            marker = marker_factory("down", True)
            if len(visible) < max_lines:
                visible.append(marker)
            else:
                visible[-1] = marker

        return visible[:max_lines]


class FixedWindowViewport:
    @staticmethod
    def clamp_start(
            *,
            total_items: int,
            current_start: int,
            max_visible: int,
    ) -> int:
        if total_items <= 0 or max_visible <= 0:
            return 0
        max_start = max(total_items - max_visible, 0)
        return max(0, min(current_start, max_start))

    @staticmethod
    def next_start(
            *,
            total_items: int,
            focus_index: int,
            current_start: int,
            max_visible: int,
    ) -> int:
        if total_items <= 0 or max_visible <= 0:
            return 0
        bounded_focus = max(0, min(focus_index, total_items - 1))
        start = FixedWindowViewport.clamp_start(
            total_items=total_items,
            current_start=current_start,
            max_visible=max_visible,
        )
        end = start + max_visible - 1
        if bounded_focus < start:
            return bounded_focus
        if bounded_focus > end:
            return bounded_focus - max_visible + 1
        return start

    @staticmethod
    def slice_items[T](
            items: list[T],
            *,
            focus_index: int,
            current_start: int,
            max_visible: int,
    ) -> tuple[list[tuple[int, T]], int, bool, bool]:
        if not items or max_visible <= 0:
            return [], 0, False, False
        start = FixedWindowViewport.next_start(
            total_items=len(items),
            focus_index=focus_index,
            current_start=current_start,
            max_visible=max_visible,
        )
        end = min(start + max_visible, len(items))
        return (
            list(enumerate(items[start:end], start=start)),
            start,
            start > 0,
            end < len(items),
        )

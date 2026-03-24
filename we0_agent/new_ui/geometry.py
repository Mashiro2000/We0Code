from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Size:
    width: int
    height: int

    def clamp(self, *, min_width: int = 0, min_height: int = 0) -> Size:
        return Size(
            width=max(self.width, min_width),
            height=max(self.height, min_height),
        )


@dataclass(frozen=True, slots=True)
class Rect:
    x: int
    y: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    def is_empty(self) -> bool:
        return self.width <= 0 or self.height <= 0

    def clamp_non_negative(self) -> Rect:
        return Rect(
            x=self.x,
            y=self.y,
            width=max(self.width, 0),
            height=max(self.height, 0),
        )

    def inset(self, *, left: int = 0, top: int = 0, right: int = 0, bottom: int = 0) -> Rect:
        return Rect(
            x=self.x + left,
            y=self.y + top,
            width=max(self.width - left - right, 0),
            height=max(self.height - top - bottom, 0),
        )

    def take_bottom(self, height: int) -> tuple[Rect, Rect]:
        taken_height = max(min(height, self.height), 0)
        taken = Rect(
            x=self.x,
            y=self.bottom - taken_height,
            width=self.width,
            height=taken_height,
        )
        remaining = Rect(
            x=self.x,
            y=self.y,
            width=self.width,
            height=max(self.height - taken_height, 0),
        )
        return remaining, taken

    def take_top(self, height: int) -> tuple[Rect, Rect]:
        taken_height = max(min(height, self.height), 0)
        taken = Rect(
            x=self.x,
            y=self.y,
            width=self.width,
            height=taken_height,
        )
        remaining = Rect(
            x=self.x,
            y=self.y + taken_height,
            width=self.width,
            height=max(self.height - taken_height, 0),
        )
        return remaining, taken

    def center(self, size: Size) -> Rect:
        width = max(min(size.width, self.width), 0)
        height = max(min(size.height, self.height), 0)
        x = self.x + max((self.width - width) // 2, 0)
        y = self.y + max((self.height - height) // 2, 0)
        return Rect(x=x, y=y, width=width, height=height)

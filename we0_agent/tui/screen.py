from __future__ import annotations

from abc import ABC, abstractmethod


class TuiScreen(ABC):
    """Base screen contract for the new terminal UI module."""

    name: str = ""

    @abstractmethod
    async def run(self) -> None:
        """Run the screen until it exits."""

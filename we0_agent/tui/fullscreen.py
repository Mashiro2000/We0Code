from __future__ import annotations

from dataclasses import dataclass
import os
import subprocess
import threading
from typing import Any, Callable, TextIO, cast

from prompt_toolkit.application import Application
from prompt_toolkit.output.base import Output
from prompt_toolkit.output.defaults import create_output
from prompt_toolkit.output.vt100 import Vt100_Output, flush_stdout


_SYNC_BEGIN = "\x1b[?2026h"
_SYNC_END = "\x1b[?2026l"
_MOUSE_BUTTON_TRACKING_ENABLE = "\x1b[?1002h"
_MOUSE_BUTTON_TRACKING_DISABLE = "\x1b[?1002l"


class EnvironmentFlagParser:
    _TRUTHY = frozenset({"1", "true", "yes", "on"})
    _FALSY = frozenset({"0", "false", "no", "off"})

    @staticmethod
    def is_truthy(value: str | bool | None) -> bool:
        if not value:
            return False
        if isinstance(value, bool):
            return value
        return value.strip().lower() in EnvironmentFlagParser._TRUTHY

    @staticmethod
    def is_defined_falsy(value: str | bool | None) -> bool:
        if value is None:
            return False
        if isinstance(value, bool):
            return not value
        if not value:
            return False
        return value.strip().lower() in EnvironmentFlagParser._FALSY


class TmuxControlModeDetector:
    _lock = threading.Lock()
    _cached: bool | None = None

    @staticmethod
    def reset_for_testing() -> None:
        with TmuxControlModeDetector._lock:
            TmuxControlModeDetector._cached = None

    @staticmethod
    def is_tmux_control_mode() -> bool:
        with TmuxControlModeDetector._lock:
            if TmuxControlModeDetector._cached is None:
                TmuxControlModeDetector._cached = (
                    TmuxControlModeDetector._probe_tmux_control_mode_sync()
                )
            return TmuxControlModeDetector._cached

    @staticmethod
    def _probe_tmux_control_mode_sync() -> bool:
        if TmuxControlModeDetector._is_tmux_control_mode_env_heuristic():
            return True
        if not os.environ.get("TMUX"):
            return False
        if os.environ.get("TERM_PROGRAM"):
            return False
        try:
            result = subprocess.run(
                ["tmux", "display-message", "-p", "#{client_control_mode}"],
                check=False,
                capture_output=True,
                text=True,
                timeout=2.0,
            )
        except Exception:
            return False
        if result.returncode != 0:
            return False
        return result.stdout.strip() == "1"

    @staticmethod
    def _is_tmux_control_mode_env_heuristic() -> bool:
        if not os.environ.get("TMUX"):
            return False
        if os.environ.get("TERM_PROGRAM") != "iTerm.app":
            return False
        term = os.environ.get("TERM", "")
        return not term.startswith("screen") and not term.startswith("tmux")


class TerminalCapabilityDetector:
    @staticmethod
    def is_synchronized_output_supported() -> bool:
        if os.environ.get("TMUX"):
            return False

        term_program = os.environ.get("TERM_PROGRAM")
        term = os.environ.get("TERM", "")

        if term_program in {
            "iTerm.app",
            "WezTerm",
            "WarpTerminal",
            "ghostty",
            "contour",
            "vscode",
            "alacritty",
        }:
            return True

        if "kitty" in term or os.environ.get("KITTY_WINDOW_ID"):
            return True
        if term == "xterm-ghostty":
            return True
        if term.startswith("foot"):
            return True
        if "alacritty" in term:
            return True
        if os.environ.get("ZED_TERM"):
            return True
        if os.environ.get("WT_SESSION"):
            return True

        vte_version = os.environ.get("VTE_VERSION")
        if vte_version:
            try:
                return int(vte_version) >= 6800
            except ValueError:
                return False
        return False


@dataclass(slots=True, frozen=True)
class FullscreenCapability:
    synchronized_output_supported: bool
    tmux_control_mode: bool
    mouse_tracking_enabled: bool
    mouse_clicks_enabled: bool
    min_redraw_interval: float


class FullscreenCapabilityResolver:
    @staticmethod
    def resolve() -> FullscreenCapability:
        tmux_control_mode = TmuxControlModeDetector.is_tmux_control_mode()
        synchronized_output_supported = (
            TerminalCapabilityDetector.is_synchronized_output_supported()
            and not tmux_control_mode
        )
        mouse_tracking_enabled = (
            not tmux_control_mode
            and not EnvironmentFlagParser.is_truthy(os.environ.get("CLAUDE_CODE_DISABLE_MOUSE"))
        )
        mouse_clicks_enabled = (
            mouse_tracking_enabled
            and not EnvironmentFlagParser.is_truthy(
                os.environ.get("CLAUDE_CODE_DISABLE_MOUSE_CLICKS")
            )
        )
        return FullscreenCapability(
            synchronized_output_supported=synchronized_output_supported,
            tmux_control_mode=tmux_control_mode,
            mouse_tracking_enabled=mouse_tracking_enabled,
            mouse_clicks_enabled=mouse_clicks_enabled,
            min_redraw_interval=1.0 / 120.0,
        )


class SynchronizedVt100Output(Vt100_Output):
    def __init__(
            self,
            *,
            wrapped: Vt100_Output,
            synchronized_output: bool,
    ) -> None:
        stdout = cast(TextIO, wrapped.stdout)
        super().__init__(
            stdout=stdout,
            get_size=wrapped._get_size,
            term=wrapped.term,
            default_color_depth=wrapped.default_color_depth,
            enable_bell=wrapped.enable_bell,
            enable_cpr=wrapped.enable_cpr,
        )
        self._synchronized_output = synchronized_output

    def flush(self) -> None:
        if not self._buffer:
            return
        data = "".join(self._buffer)
        self._buffer = []
        stdout = cast(TextIO, self.stdout)
        if self._synchronized_output:
            flush_stdout(stdout, f"{_SYNC_BEGIN}{data}{_SYNC_END}")
            return
        flush_stdout(stdout, data)

    def enable_mouse_support(self) -> None:
        super().enable_mouse_support()
        self.write_raw(_MOUSE_BUTTON_TRACKING_ENABLE)

    def disable_mouse_support(self) -> None:
        self.write_raw(_MOUSE_BUTTON_TRACKING_DISABLE)
        super().disable_mouse_support()


class PromptToolkitOutputFactory:
    @staticmethod
    def create(capability: FullscreenCapability) -> Output:
        output = create_output()
        if not isinstance(output, Vt100_Output):
            return output
        return SynchronizedVt100Output(
            wrapped=output,
            synchronized_output=capability.synchronized_output_supported,
        )


class SmoothResizeApplication(Application[Any]):
    """Fullscreen Application that avoids prompt_toolkit's erase-then-redraw path."""

    def __init__(
            self,
            *args,
            on_resize: Callable[[int, int], None] | None = None,
            **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._on_resize_callback = on_resize
        self._preserve_alternate_screen_on_exit = False
        original_reset = self.renderer.reset

        def _reset_wrapper(*args, **kwargs) -> None:
            scroll = False
            leave_alternate_screen = kwargs.pop("leave_alternate_screen", True)
            if len(args) >= 1:
                scroll = bool(args[0])
            if len(args) >= 2:
                leave_alternate_screen = bool(args[1])
            if self._preserve_alternate_screen_on_exit:
                leave_alternate_screen = False
            original_reset(
                _scroll=scroll,
                leave_alternate_screen=leave_alternate_screen,
            )

        setattr(cast(Any, self.renderer), "reset", _reset_wrapper)

    def preserve_alternate_screen_on_exit(self, enabled: bool = True) -> None:
        self._preserve_alternate_screen_on_exit = enabled

    def _on_resize(self) -> None:
        if not self.full_screen:
            super()._on_resize()
            return
        size = self.output.get_size()
        if self._on_resize_callback is not None:
            self._on_resize_callback(size.columns, size.rows)
        self._redraw()

from __future__ import annotations

import os
import select
import subprocess
import sys
import termios
import time
from typing import Literal, cast


TerminalThemeName = Literal["dark", "light"]


class TerminalThemeColorParser:
    @staticmethod
    def parse_osc_response(response: str) -> TerminalThemeName | None:
        if not response:
            return None
        payload = response
        if payload.startswith("\x1b]11;"):
            payload = payload[len("\x1b]11;"):]
        if payload.endswith("\x07"):
            payload = payload[:-1]
        if payload.endswith("\x1b\\"):
            payload = payload[:-2]
        return TerminalThemeColorParser._theme_from_osc_color(payload)

    @staticmethod
    def parse_colorfgbg(colorfgbg: str | None) -> TerminalThemeName | None:
        if not colorfgbg:
            return None
        parts = colorfgbg.split(";")
        background = parts[-1]
        if not background:
            return None
        try:
            background_index = int(background)
        except ValueError:
            return None
        if background_index < 0 or background_index > 15:
            return None
        return "dark" if background_index <= 6 or background_index == 8 else "light"

    @staticmethod
    def _theme_from_osc_color(data: str) -> TerminalThemeName | None:
        rgb = TerminalThemeColorParser._parse_osc_rgb(data)
        if rgb is None:
            return None
        red, green, blue = rgb
        luminance = (0.2126 * red) + (0.7152 * green) + (0.0722 * blue)
        return "light" if luminance > 0.5 else "dark"

    @staticmethod
    def _parse_osc_rgb(data: str) -> tuple[float, float, float] | None:
        if data.startswith("rgb:") or data.startswith("rgba:"):
            _, _, payload = data.partition(":")
            components = payload.split("/")
            if len(components) < 3:
                return None
            parsed = [TerminalThemeColorParser._hex_component(component) for component in components[:3]]
            if any(component is None for component in parsed):
                return None
            return cast(tuple[float, float, float], tuple(parsed[:3]))
        if data.startswith("#"):
            payload = data[1:]
            if len(payload) % 3 != 0 or not payload:
                return None
            component_width = len(payload) // 3
            parsed = [
                TerminalThemeColorParser._hex_component(payload[index:index + component_width])
                for index in range(0, len(payload), component_width)
            ]
            if any(component is None for component in parsed):
                return None
            return cast(tuple[float, float, float], tuple(parsed[:3]))
        return None

    @staticmethod
    def _hex_component(component: str) -> float | None:
        if not component or len(component) > 4:
            return None
        try:
            value = int(component, 16)
        except ValueError:
            return None
        maximum = (16 ** len(component)) - 1
        if maximum <= 0:
            return None
        return value / maximum


class ColorFgBgTerminalThemeDetector:
    @staticmethod
    def detect() -> TerminalThemeName | None:
        return TerminalThemeColorParser.parse_colorfgbg(os.environ.get("COLORFGBG"))


class Osc11TerminalThemeDetector:
    _QUERY = b"\x1b]11;?\x07"
    _TIMEOUT_SECONDS = 0.15

    @staticmethod
    def detect() -> TerminalThemeName | None:
        if sys.platform == "win32":
            return None
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            return None
        try:
            return Osc11TerminalThemeDetector._detect_from_tty()
        except Exception:
            return None

    @staticmethod
    def _detect_from_tty() -> TerminalThemeName | None:
        tty_fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
        original_attrs = termios.tcgetattr(tty_fd)
        raw_attrs = termios.tcgetattr(tty_fd)
        raw_attrs[3] = raw_attrs[3] & ~termios.ICANON & ~termios.ECHO
        raw_attrs[6][termios.VMIN] = 0
        raw_attrs[6][termios.VTIME] = 0
        try:
            termios.tcsetattr(tty_fd, termios.TCSANOW, raw_attrs)
            os.write(tty_fd, Osc11TerminalThemeDetector._QUERY)
            response = Osc11TerminalThemeDetector._read_response(tty_fd)
        finally:
            termios.tcsetattr(tty_fd, termios.TCSANOW, original_attrs)
            os.close(tty_fd)
        if not response:
            return None
        return TerminalThemeColorParser.parse_osc_response(response.decode("utf-8", errors="ignore"))

    @staticmethod
    def _read_response(tty_fd: int) -> bytes:
        response = bytearray()
        deadline = time.monotonic() + Osc11TerminalThemeDetector._TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            remaining = max(deadline - time.monotonic(), 0.0)
            readable, _, _ = select.select([tty_fd], [], [], remaining)
            if not readable:
                break
            chunk = os.read(tty_fd, 256)
            if not chunk:
                continue
            response.extend(chunk)
            if b"\x07" in response or b"\x1b\\" in response:
                break
        return bytes(response)


class MacOsAppearanceThemeDetector:
    @staticmethod
    def detect() -> TerminalThemeName | None:
        if sys.platform != "darwin":
            return None
        try:
            result = subprocess.run(
                ["defaults", "read", "-g", "AppleInterfaceStyle"],
                capture_output=True,
                text=True,
                check=False,
                timeout=0.5,
            )
        except Exception:
            return None
        if result.returncode == 0 and "dark" in result.stdout.strip().lower():
            return "dark"
        return "light"


class TerminalThemeResolver:
    _cached: TerminalThemeName | None = None

    @staticmethod
    def resolve_startup_theme() -> TerminalThemeName:
        if TerminalThemeResolver._cached is None:
            TerminalThemeResolver._cached = (
                Osc11TerminalThemeDetector.detect()
                or ColorFgBgTerminalThemeDetector.detect()
                or MacOsAppearanceThemeDetector.detect()
                or "dark"
            )
        return TerminalThemeResolver._cached

    @staticmethod
    def reset_for_testing() -> None:
        TerminalThemeResolver._cached = None

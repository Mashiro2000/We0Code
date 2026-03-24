from __future__ import annotations

import argparse
import random
import time
from dataclasses import dataclass

from rich.align import Align
from rich.console import Group
from rich.live import Live
from rich.panel import Panel
from rich.text import Text

LARGE_LOGO_LINES: tuple[str, ...] = (
    "██╗    ██╗███████╗ ·   ██████╗",
    "██║    ██║██╔════╝   ██╔^ ^ ██╗",
    "██║ █╗ ██║█████╗     ██║• • ██║",
    "██║███╗██║██╔══╝     ██║    ██║",
    "╚███╔███╔╝███████╗ · ╚██████╔╝",
    " ╚══╝╚══╝ ╚══════╝    ╚═════╝",
)

SMALL_LOGO_LINES: tuple[str, ...] = (
    "╦ ╦ ┌─┐  ·  ╭─╮",
    "║║║ ├┤      │ │",
    "╚╩╝ └─┘  ·  ╰─╯",
)

LOGO_VARIANTS: dict[str, tuple[str, ...]] = {
    "small": SMALL_LOGO_LINES,
    "large": LARGE_LOGO_LINES,
}

SCAN_PATTERNS: tuple[str, ...] = (
    "left_to_right",
    "top_to_bottom",
    "diag_down",
    "right_to_left",
    "bottom_to_top",
    "diag_up",
)

SCAN_COLORS: tuple[str, ...] = (
    "bold yellow",
    "bold bright_cyan",
    "bold bright_magenta",
    "bold bright_green",
    "bold bright_blue",
)

BASE_STYLE = "bold white"


@dataclass(frozen=True)
class ScanState:
    pattern: str
    color: str
    progress: float


def _clamp_progress(value: float) -> float:
    return max(0.0, min(value, 1.0))


def _resolve_scan_state(
    *,
    current: float,
    pattern: str,
    cycle_seconds: float,
) -> ScanState:
    if pattern != "cycle":
        slot = 0
        progress = (current / max(cycle_seconds, 0.1)) % 1.0
        rng = random.Random(f"{pattern}:{int(current // max(cycle_seconds, 0.1))}")
        return ScanState(
            pattern=pattern,
            color=rng.choice(SCAN_COLORS),
            progress=_clamp_progress(progress),
        )

    span = max(cycle_seconds, 0.1)
    slot = int(current / span)
    progress = (current / span) - slot
    rng = random.Random(f"cycle:{slot}")
    return ScanState(
        pattern=SCAN_PATTERNS[slot % len(SCAN_PATTERNS)],
        color=rng.choice(SCAN_COLORS),
        progress=_clamp_progress(progress),
    )


def _is_scanned(
    *,
    row: int,
    col: int,
    width: int,
    rows: int,
    band: int,
    state: ScanState,
) -> bool:
    band_width = max(band, 1)
    if state.pattern == "left_to_right":
        center = -band_width + state.progress * (width + band_width * 2)
        return abs(col - center) <= band_width
    if state.pattern == "right_to_left":
        center = width + band_width - state.progress * (width + band_width * 2)
        return abs(col - center) <= band_width
    if state.pattern == "top_to_bottom":
        center = -band_width + state.progress * (rows + band_width * 2)
        return abs(row - center) <= band_width
    if state.pattern == "bottom_to_top":
        center = rows + band_width - state.progress * (rows + band_width * 2)
        return abs(row - center) <= band_width
    if state.pattern == "diag_down":
        extent = width + rows - 2
        center = -band_width + state.progress * (extent + band_width * 2)
        return abs((col + row) - center) <= band_width
    if state.pattern == "diag_up":
        extent = width + rows - 2
        center = width - 1 + band_width - state.progress * (extent + band_width * 2)
        return abs((col - row) - center) <= band_width
    return False


def build_logo_text(
    *,
    logo_lines: tuple[str, ...],
    now: float | None = None,
    animated: bool = True,
    band: int = 2,
    pattern: str = "cycle",
    cycle_seconds: float = 2.4,
) -> tuple[Text, ScanState]:
    current = time.monotonic() if now is None else now
    scan_state = _resolve_scan_state(
        current=current,
        pattern=pattern,
        cycle_seconds=cycle_seconds,
    )
    text = Text()
    width = max(len(line) for line in logo_lines)
    rows = len(logo_lines)

    for row, line in enumerate(logo_lines):
        padded = line.ljust(width)
        for col, ch in enumerate(padded):
            if ch == " ":
                style = ""
            elif not animated:
                style = BASE_STYLE
            elif _is_scanned(
                row=row,
                col=col,
                width=width,
                rows=rows,
                band=band,
                state=scan_state,
            ):
                style = scan_state.color
            else:
                style = BASE_STYLE
            text.append(ch, style=style)
        if row != rows - 1:
            text.append("\n")
    return text, scan_state


def build_frame(
    *,
    logo_lines: tuple[str, ...],
    now: float | None = None,
    animated: bool = True,
    band: int = 2,
    pattern: str = "cycle",
    cycle_seconds: float = 2.4,
) -> Panel:
    logo, scan_state = build_logo_text(
        logo_lines=logo_lines,
        now=now,
        animated=animated,
        band=band,
        pattern=pattern,
        cycle_seconds=cycle_seconds,
    )
    subtitle = "Press Ctrl-C to exit" if animated else "Static end state"
    detail = (
        f"mode: {scan_state.pattern} | color: {scan_state.color.replace('bold ', '')}"
        if animated
        else "white logo"
    )
    body = Group(
        Align.center(logo),
        Text(""),
        Align.center(Text(detail, style="grey62")),
    )
    return Panel(
        body,
        border_style="grey35" if animated else "white",
        padding=(0, 1) if logo_lines is SMALL_LOGO_LINES else (1, 2),
        title="[bold white]We·0[/bold white]",
        subtitle=subtitle,
        subtitle_align="right",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Rich demo for the We·0 logo scan animation.")
    parser.add_argument("--duration", type=float, default=12.0, help="Animation duration in seconds.")
    parser.add_argument("--fps", type=float, default=16.0, help="Refresh rate.")
    parser.add_argument("--band", type=int, default=2, help="Width of the scan band.")
    parser.add_argument(
        "--pattern",
        choices=("cycle",) + SCAN_PATTERNS,
        default="cycle",
        help="Scan pattern. 'cycle' rotates across multiple directions.",
    )
    parser.add_argument(
        "--cycle-seconds",
        type=float,
        default=2.4,
        help="How long each scan mode stays active before switching.",
    )
    parser.add_argument(
        "--variant",
        choices=tuple(LOGO_VARIANTS),
        default="large",
        help="Logo size variant.",
    )
    parser.add_argument("--loop", action="store_true", help="Run until interrupted.")
    parser.add_argument(
        "--stay-animated",
        action="store_true",
        help="Keep the animated frame on exit instead of switching to a static end state.",
    )
    args = parser.parse_args()
    logo_lines = LOGO_VARIANTS[args.variant]

    refresh_per_second = max(args.fps, 1.0)
    frame_delay = 1.0 / refresh_per_second

    with Live(
        build_frame(
            logo_lines=logo_lines,
            animated=True,
            band=args.band,
            pattern=args.pattern,
            cycle_seconds=args.cycle_seconds,
        ),
        refresh_per_second=refresh_per_second,
        screen=False,
    ) as live:
        start = time.monotonic()
        try:
            while args.loop or (time.monotonic() - start) < max(args.duration, 0.1):
                live.update(
                    build_frame(
                        logo_lines=logo_lines,
                        now=time.monotonic(),
                        animated=True,
                        band=args.band,
                        pattern=args.pattern,
                        cycle_seconds=args.cycle_seconds,
                    )
                )
                time.sleep(frame_delay)
        except KeyboardInterrupt:
            pass

        final_frame = build_frame(
            logo_lines=logo_lines,
            animated=False,
            band=args.band,
            pattern=args.pattern,
            cycle_seconds=args.cycle_seconds,
        )
        if args.stay_animated:
            final_frame = build_frame(
                logo_lines=logo_lines,
                now=time.monotonic(),
                animated=True,
                band=args.band,
                pattern=args.pattern,
                cycle_seconds=args.cycle_seconds,
            )
        live.update(final_frame)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

from __future__ import annotations

import asyncio
import sys
import threading
import time
from collections.abc import AsyncGenerator, Callable
from enum import Enum, auto


class KeyEvent(Enum):
    UP = auto()
    DOWN = auto()
    SHIFT_UP = auto()
    SHIFT_DOWN = auto()
    LEFT = auto()
    RIGHT = auto()
    ENTER = auto()
    ESCAPE = auto()
    TAB = auto()
    SPACE = auto()
    CTRL_A = auto()
    CTRL_E = auto()
    CTRL_S = auto()
    CTRL_V = auto()
    CTRL_Y = auto()
    NUM_1 = auto()
    NUM_2 = auto()
    NUM_3 = auto()
    NUM_4 = auto()
    NUM_5 = auto()
    BACKSPACE = auto()


KeyInput = KeyEvent | str


class KeyboardListener:
    def __init__(self) -> None:
        self._queue: asyncio.Queue[KeyInput] = asyncio.Queue()
        self._cancel_event = threading.Event()
        self._pause_event = threading.Event()
        self._paused_event = threading.Event()
        self._listener: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    async def start(self) -> None:
        if self._listener is not None:
            return
        self._loop = asyncio.get_running_loop()

        def emit(event: KeyInput) -> None:
            if self._loop is None:
                return
            self._loop.call_soon_threadsafe(self._queue.put_nowait, event)

        self._listener = threading.Thread(
            target=_listen_for_keyboard_thread,
            args=(self._cancel_event, self._pause_event, self._paused_event, emit),
            name="we0-keyboard-listener",
            daemon=True,
        )
        self._listener.start()

    async def stop(self) -> None:
        self._cancel_event.set()
        self._pause_event.clear()
        if self._listener and self._listener.is_alive():
            await asyncio.to_thread(self._listener.join)

    def _pause_sync(self) -> None:
        self._pause_event.set()
        self._paused_event.wait()

    async def pause(self) -> None:
        await asyncio.to_thread(self._pause_sync)

    def _resume_sync(self) -> None:
        self._pause_event.clear()
        while self._paused_event.is_set() and not self._cancel_event.is_set():
            time.sleep(0.01)

    async def resume(self) -> None:
        await asyncio.to_thread(self._resume_sync)

    async def get(self) -> KeyInput:
        return await self._queue.get()


async def listen_for_keyboard() -> AsyncGenerator[KeyInput]:
    listener = KeyboardListener()
    await listener.start()

    try:
        while True:
            yield await listener.get()
    finally:
        await listener.stop()


def _read_escape_sequence(
        *,
        read_next_byte: Callable[[float], bytes],
        cancel: threading.Event,
) -> bytes:
    sequence = b"\x1b"
    first = read_next_byte(0.03)
    if not first:
        return sequence
    sequence += first

    # SS3 application-cursor mode, e.g. ESC O A / B / C / D
    if first == b"O":
        second = read_next_byte(0.03)
        if second:
            sequence += second
        return sequence

    # CSI sequence, e.g. ESC [ A or ESC [ 1 ; 2 B
    if first != b"[":
        return sequence

    while not cancel.is_set():
        fragment = read_next_byte(0.03)
        if not fragment:
            break
        sequence += fragment
        if 0x40 <= fragment[0] <= 0x7E:
            break

    return sequence


def _listen_for_keyboard_thread(
        cancel: threading.Event,
        pause: threading.Event,
        paused: threading.Event,
        emit: Callable[[KeyInput], None],
) -> None:
    if sys.platform == "win32":
        _listen_for_keyboard_windows(cancel, pause, paused, emit)
    else:
        _listen_for_keyboard_unix(cancel, pause, paused, emit)


def _listen_for_keyboard_unix(
        cancel: threading.Event,
        pause: threading.Event,
        paused: threading.Event,
        emit: Callable[[KeyInput], None],
) -> None:
    if sys.platform == "win32":
        raise RuntimeError("Unix keyboard listener requires a non-Windows platform")

    import termios

    fd = sys.stdin.fileno()
    oldterm = termios.tcgetattr(fd)
    rawattr = termios.tcgetattr(fd)
    # Disable software flow control so Ctrl-S / Ctrl-Q reach the app instead of
    # freezing terminal output.
    rawattr[0] = rawattr[0] & ~termios.IXON & ~termios.IXOFF
    # Disable signal-generating control chars and BSD/macOS extended line
    # discipline so Ctrl-Y/Ctrl-Z don't suspend the whole process while the
    # slash-panel listeners own the terminal.
    rawattr[3] = rawattr[3] & ~termios.ICANON & ~termios.ECHO & ~termios.ISIG
    if hasattr(termios, "IEXTEN"):
        rawattr[3] = rawattr[3] & ~termios.IEXTEN
    rawattr[6][termios.VMIN] = 0
    rawattr[6][termios.VTIME] = 0
    raw_enabled = False

    def enable_raw() -> None:
        nonlocal raw_enabled
        if raw_enabled:
            return
        termios.tcsetattr(fd, termios.TCSANOW, rawattr)
        raw_enabled = True

    def disable_raw() -> None:
        nonlocal raw_enabled
        if not raw_enabled:
            return
        termios.tcsetattr(fd, termios.TCSANOW, oldterm)
        raw_enabled = False

    enable_raw()

    def _utf8_len(first_byte: int) -> int:
        if first_byte & 0b1000_0000 == 0:
            return 1
        if first_byte & 0b1110_0000 == 0b1100_0000:
            return 2
        if first_byte & 0b1111_0000 == 0b1110_0000:
            return 3
        if first_byte & 0b1111_1000 == 0b1111_0000:
            return 4
        return 1

    def _read_next_byte(timeout_seconds: float = 0.12) -> bytes:
        deadline = time.monotonic() + timeout_seconds
        while not cancel.is_set() and time.monotonic() < deadline:
            try:
                b = sys.stdin.buffer.read(1)
            except (OSError, ValueError):
                b = b""
            if b:
                return b
            time.sleep(0.001)
        return b""

    try:
        while not cancel.is_set():
            if pause.is_set():
                disable_raw()
                paused.set()
                time.sleep(0.01)
                continue
            if paused.is_set():
                paused.clear()
                enable_raw()

            try:
                c = sys.stdin.buffer.read(1)
            except (OSError, ValueError):
                c = b""

            if not c:
                if cancel.is_set():
                    break
                time.sleep(0.01)
                continue

            if c == b"\x1b":
                sequence = _read_escape_sequence(
                    read_next_byte=_read_next_byte,
                    cancel=cancel,
                )
                event = _ARROW_KEY_MAP.get(sequence)
                if event is not None:
                    emit(event)
                elif sequence == b"\x1b":
                    emit(KeyEvent.ESCAPE)
            elif c in (b"\r", b"\n"):
                emit(KeyEvent.ENTER)
            elif c == b" ":
                emit(KeyEvent.SPACE)
            elif c == b"\t":
                emit(KeyEvent.TAB)
            elif c == b"\x01":  # Ctrl+A
                emit(KeyEvent.CTRL_A)
            elif c == b"\x05":  # Ctrl+E
                emit(KeyEvent.CTRL_E)
            elif c == b"\x13":  # Ctrl+S
                emit(KeyEvent.CTRL_S)
            elif c == b"\x16":  # Ctrl+V
                emit(KeyEvent.CTRL_V)
            elif c == b"\x19":  # Ctrl+Y
                emit(KeyEvent.CTRL_Y)
            elif c == b"\x03":  # Ctrl+C
                emit("CtrlC")
            elif c in (b"\x7f", b"\x08"):
                emit(KeyEvent.BACKSPACE)
            elif c == b"1":
                emit(KeyEvent.NUM_1)
            elif c == b"2":
                emit(KeyEvent.NUM_2)
            elif c == b"3":
                emit(KeyEvent.NUM_3)
            elif c == b"4":
                emit(KeyEvent.NUM_4)
            elif c == b"5":
                emit(KeyEvent.NUM_5)
            elif c[0] >= 0x80:
                needed = _utf8_len(c[0])
                if needed > 1:
                    data = bytearray(c)
                    # 多字节字符在某些输入法/终端下到达存在轻微抖动；给更充足等待窗口，
                    # 避免因为超时过短导致字符被误丢弃。
                    while len(data) < needed:
                        nxt = _read_next_byte()
                        if not nxt:
                            break
                        data.extend(nxt)
                    if len(data) < needed and not cancel.is_set():
                        extra_deadline = time.monotonic() + 0.25
                        while len(data) < needed and time.monotonic() < extra_deadline:
                            nxt = _read_next_byte(timeout_seconds=0.05)
                            if not nxt:
                                continue
                            data.extend(nxt)
                    if len(data) == needed:
                        try:
                            ch = bytes(data).decode("utf-8")
                        except UnicodeDecodeError:
                            continue
                        if ch and ch.isprintable():
                            emit(ch)
            elif c == b"\x14":
                emit("CtrlT")
            elif 32 <= c[0] <= 126:
                emit(chr(c[0]))
    finally:
        termios.tcsetattr(fd, termios.TCSAFLUSH, oldterm)


def _listen_for_keyboard_windows(
        cancel: threading.Event,
        pause: threading.Event,
        paused: threading.Event,
        emit: Callable[[KeyInput], None],
) -> None:
    if sys.platform != "win32":
        raise RuntimeError("Windows keyboard listener requires a Windows platform")

    import msvcrt

    while not cancel.is_set():
        if pause.is_set():
            paused.set()
            time.sleep(0.01)
            continue
        if paused.is_set():
            paused.clear()

        if msvcrt.kbhit():
            c = msvcrt.getch()

            if c in (b"\x00", b"\xe0"):
                extended = msvcrt.getch()
                event = _WINDOWS_KEY_MAP.get(extended)
                if event is not None:
                    emit(event)
            elif c == b"\x1b":
                sequence = c
                for _ in range(2):
                    if cancel.is_set():
                        break
                    fragment = msvcrt.getch() if msvcrt.kbhit() else b""
                    if not fragment:
                        break
                    sequence += fragment
                    if sequence in _ARROW_KEY_MAP:
                        break

                event = _ARROW_KEY_MAP.get(sequence)
                if event is not None:
                    emit(event)
                elif sequence == b"\x1b":
                    emit(KeyEvent.ESCAPE)
            elif c in (b"\r", b"\n"):
                emit(KeyEvent.ENTER)
            elif c == b" ":
                emit(KeyEvent.SPACE)
            elif c == b"\t":
                emit(KeyEvent.TAB)
            elif c == b"\x01":  # Ctrl+A
                emit(KeyEvent.CTRL_A)
            elif c == b"\x05":  # Ctrl+E
                emit(KeyEvent.CTRL_E)
            elif c == b"\x13":  # Ctrl+S
                emit(KeyEvent.CTRL_S)
            elif c == b"\x16":  # Ctrl+V
                emit(KeyEvent.CTRL_V)
            elif c == b"\x19":  # Ctrl+Y
                emit(KeyEvent.CTRL_Y)
            elif c == b"\x03":  # Ctrl+C
                emit("CtrlC")
            elif c in (b"\x08", b"\x7f"):
                emit(KeyEvent.BACKSPACE)
            elif c == b"1":
                emit(KeyEvent.NUM_1)
            elif c == b"2":
                emit(KeyEvent.NUM_2)
            elif c == b"3":
                emit(KeyEvent.NUM_3)
            elif c == b"4":
                emit(KeyEvent.NUM_4)
            elif c == b"5":
                emit(KeyEvent.NUM_5)
            elif len(c) == 1 and 32 <= c[0] <= 126:
                emit(chr(c[0]))
        else:
            if cancel.is_set():
                break
            time.sleep(0.01)


_ARROW_KEY_MAP: dict[bytes, KeyEvent] = {
    b"\x1b[A": KeyEvent.UP,
    b"\x1b[B": KeyEvent.DOWN,
    b"\x1b[1;2A": KeyEvent.SHIFT_UP,
    b"\x1b[1;2B": KeyEvent.SHIFT_DOWN,
    b"\x1b[C": KeyEvent.RIGHT,
    b"\x1b[D": KeyEvent.LEFT,
    b"\x1bOA": KeyEvent.UP,
    b"\x1bOB": KeyEvent.DOWN,
    b"\x1bOC": KeyEvent.RIGHT,
    b"\x1bOD": KeyEvent.LEFT,
}

_WINDOWS_KEY_MAP: dict[bytes, KeyEvent] = {
    b"H": KeyEvent.UP,
    b"P": KeyEvent.DOWN,
    b"M": KeyEvent.RIGHT,
    b"K": KeyEvent.LEFT,
}

if __name__ == "__main__":

    async def dev_main():
        async for event in listen_for_keyboard():
            print(event)


    asyncio.run(dev_main())

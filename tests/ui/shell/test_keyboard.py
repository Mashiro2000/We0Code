import threading

from we0_agent.ui.keyboard import KeyEvent, _ARROW_KEY_MAP, _read_escape_sequence


def test_read_escape_sequence_parses_csi_arrow_key() -> None:
    payload = iter([b"[", b"A"])
    cancel = threading.Event()

    sequence = _read_escape_sequence(
        read_next_byte=lambda _timeout=0.03: next(payload, b""),
        cancel=cancel,
    )

    assert sequence == b"\x1b[A"
    assert _ARROW_KEY_MAP[sequence] is KeyEvent.UP


def test_read_escape_sequence_parses_application_cursor_arrow_key() -> None:
    payload = iter([b"O", b"D"])
    cancel = threading.Event()

    sequence = _read_escape_sequence(
        read_next_byte=lambda _timeout=0.03: next(payload, b""),
        cancel=cancel,
    )

    assert sequence == b"\x1bOD"
    assert _ARROW_KEY_MAP[sequence] is KeyEvent.LEFT


def test_read_escape_sequence_parses_shift_csi_arrow_key() -> None:
    payload = iter([b"[", b"1", b";", b"2", b"B"])
    cancel = threading.Event()

    sequence = _read_escape_sequence(
        read_next_byte=lambda _timeout=0.03: next(payload, b""),
        cancel=cancel,
    )

    assert sequence == b"\x1b[1;2B"
    assert _ARROW_KEY_MAP[sequence] is KeyEvent.SHIFT_DOWN

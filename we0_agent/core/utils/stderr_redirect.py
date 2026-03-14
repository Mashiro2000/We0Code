"""
stderr redirection — manages stderr output redirection to logger.

Call redirect_stderr_to_logger() before starting TUI to handle fd=2,
routing third-party library warnings and MCP server output through loguru.
"""
from __future__ import annotations

import codecs
import contextlib
import locale
import os
import sys
import threading
from collections.abc import Iterator
from typing import IO

from loguru import logger


class StderrRedirector:
    def __init__(self, level: str = "WARNING") -> None:
        self._level = level
        self._encoding: str | None = None
        self._installed = False
        self._lock = threading.Lock()
        self._original_fd: int | None = None
        self._read_fd: int | None = None
        self._thread: threading.Thread | None = None

    def install(self) -> None:
        with self._lock:
            if self._installed:
                return
            with contextlib.suppress(Exception):
                sys.stderr.flush()
            if self._original_fd is None:
                with contextlib.suppress(OSError):
                    self._original_fd = os.dup(2)
            if self._encoding is None:
                self._encoding = (
                    sys.stderr.encoding or locale.getpreferredencoding(False) or "utf-8"
                )
            read_fd, write_fd = os.pipe()
            os.dup2(write_fd, 2)
            # 用 write_fd 构造 sys.stderr 替代对象，在关闭 write_fd 前
            self._original_stderr = sys.stderr
            sys.stderr = os.fdopen(write_fd, "w", encoding=self._encoding, errors="replace", closefd=True)  # type: ignore[assignment]
            self._read_fd = read_fd
            self._thread = threading.Thread(
                target=self._drain, name="we0-stderr-redirect", daemon=True
            )
            self._thread.start()
            self._installed = True

    def uninstall(self) -> None:
        with self._lock:
            if not self._installed:
                return
            if self._original_fd is not None:
                os.dup2(self._original_fd, 2)
            if hasattr(self, "_original_stderr"):
                sys.stderr = self._original_stderr
            self._installed = False
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def _drain(self) -> None:
        buffer = ""
        read_fd = self._read_fd
        if read_fd is None:
            return
        encoding = self._encoding or "utf-8"
        decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
        try:
            while True:
                chunk = os.read(read_fd, 4096)
                if not chunk:
                    break
                buffer += decoder.decode(chunk)
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    self._log_line(line)
        except Exception:
            pass
        finally:
            buffer += decoder.decode(b"", final=True)
            if buffer:
                self._log_line(buffer)
            with contextlib.suppress(OSError):
                os.close(read_fd)

    def _log_line(self, line: str) -> None:
        text = line.rstrip("\r")
        if not text:
            return
        logger.opt(depth=2).log(self._level, text)

    def open_original_stderr_handle(self) -> IO[bytes] | None:
        if self._original_fd is None:
            return None
        dup_fd = os.dup(self._original_fd)
        os.set_inheritable(dup_fd, True)
        return os.fdopen(dup_fd, "wb", closefd=True)


_redirector: StderrRedirector | None = None


def redirect_stderr_to_logger(level: str = "WARNING") -> None:
    global _redirector
    if _redirector is None:
        _redirector = StderrRedirector(level=level)
    _redirector.install()


def restore_stderr() -> None:
    if _redirector is not None:
        _redirector.uninstall()


@contextlib.contextmanager
def open_original_stderr() -> Iterator[IO[bytes] | None]:
    redirector = _redirector
    if redirector is None:
        yield None
        return
    stream = redirector.open_original_stderr_handle()
    try:
        yield stream
    finally:
        if stream is not None:
            stream.close()

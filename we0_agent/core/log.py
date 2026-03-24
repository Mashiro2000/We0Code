import tempfile
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger

from we0_agent.common.constants.constants import Constants

if TYPE_CHECKING:
    from loguru import Record

_log_ts = datetime.now(timezone.utc).strftime("%y%m%d-%H%M%S")
_log_id = uuid.uuid4().hex[:8]
_LOG_NAME = f"{_log_ts}-{_log_id}.log"

_LOG_FORMAT = "{time:YYYY-MM-DD HH:mm:ss.SSS} | {level:<8} | {name}:{function}:{line} - {message}"
_session_id_ctx: ContextVar[str | None] = ContextVar("log_session_id", default=None)
_ACTIVE_LOG_FILE: Path | None = None
_LOG_SINK_ID: int | None = None
_LOGGER_INITIALIZED = False


def _resolve_log_file() -> Path:
    candidates = (
        Path(Constants.PathConstants.LogsPath),
        Path(tempfile.gettempdir()) / "we0-agent-logs",
    )
    for directory in candidates:
        try:
            directory.mkdir(parents=True, exist_ok=True)
            log_file = directory / _LOG_NAME
            log_file.touch(exist_ok=True)
            return log_file
        except OSError:
            continue
    raise OSError("Unable to initialize a writable log directory")


def _ensure_logger_base_config() -> None:
    global _LOGGER_INITIALIZED
    if _LOGGER_INITIALIZED:
        return
    logger.remove()
    logger.configure(extra={"session_id": None}, patcher=_patch_record)
    _LOGGER_INITIALIZED = True


def _ensure_log_sink() -> Path:
    global _ACTIVE_LOG_FILE, _LOG_SINK_ID

    _ensure_logger_base_config()
    log_file = _resolve_log_file()
    if _ACTIVE_LOG_FILE == log_file and _LOG_SINK_ID is not None:
        return log_file

    if _LOG_SINK_ID is not None:
        logger.remove(_LOG_SINK_ID)

    _LOG_SINK_ID = logger.add(
        str(log_file),
        level="DEBUG",
        rotation="10 MB",
        retention="7 days",
        format=_LOG_FORMAT,
    )
    _ACTIVE_LOG_FILE = log_file
    return log_file


def current_log_file(session_id: str | None = None) -> Path:
    del session_id
    return _ensure_log_sink()


@contextmanager
def bind_log_session(session_id: str | None):
    if not session_id:
        yield
        return
    token = _session_id_ctx.set(session_id)
    try:
        yield
    finally:
        _session_id_ctx.reset(token)


def _patch_record(record: "Record") -> None:
    session_id = record["extra"].get("session_id") or _session_id_ctx.get()
    if session_id:
        record["extra"]["session_id"] = session_id


_ensure_log_sink()


def __getattr__(name: str) -> Path:
    if name == "LOG_FILE":
        return current_log_file()
    raise AttributeError(name)

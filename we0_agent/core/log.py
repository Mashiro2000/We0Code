from contextlib import contextmanager
from contextvars import ContextVar
import uuid
from datetime import datetime, timezone
from pathlib import Path

from loguru import logger

from we0_agent.common.constants.constants import Constants

_LOG_DIR = Path(Constants.PathConstants.LogsPath)
_LOG_DIR.mkdir(parents=True, exist_ok=True)
_SESSION_LOG_DIR = _LOG_DIR / "sessions"
_SESSION_LOG_DIR.mkdir(parents=True, exist_ok=True)
_log_ts = datetime.now(timezone.utc).strftime("%y%m%d-%H%M%S")
_log_id = uuid.uuid4().hex[:8]
LOG_FILE = _LOG_DIR / f"{_log_ts}-{_log_id}.log"

_LOG_FORMAT = "{time:YYYY-MM-DD HH:mm:ss.SSS} | {level:<8} | {name}:{function}:{line} - {message}"
_session_id_ctx: ContextVar[str | None] = ContextVar("log_session_id", default=None)


def _safe_session_id(session_id: str) -> str:
    return "".join(ch if ch.isalnum() or ch in ("-", "_", ".") else "_" for ch in session_id)


def session_log_file(session_id: str) -> Path:
    return _SESSION_LOG_DIR / f"{_safe_session_id(session_id)}.log"


def current_log_file(session_id: str | None = None) -> Path:
    effective_session_id = session_id or _session_id_ctx.get()
    if effective_session_id:
        return session_log_file(effective_session_id)
    return LOG_FILE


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


def _patch_record(record: dict) -> None:
    session_id = record["extra"].get("session_id") or _session_id_ctx.get()
    if session_id:
        record["extra"]["session_id"] = session_id


class _SessionLogSink:
    def __call__(self, message) -> None:
        session_id = message.record["extra"].get("session_id")
        if not session_id:
            return
        path = session_log_file(str(session_id))
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(str(message))


logger.remove()
logger.configure(extra={"session_id": None}, patcher=_patch_record)
logger.add(
    str(LOG_FILE),
    level="DEBUG",
    rotation="10 MB",
    retention="7 days",
    format=_LOG_FORMAT,
)
logger.add(
    _SessionLogSink(),
    level="DEBUG",
    format=_LOG_FORMAT,
    filter=lambda record: bool(record["extra"].get("session_id")),
)

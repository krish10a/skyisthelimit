from __future__ import annotations

import contextlib
import contextvars
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

LOG_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "WinSkydive" / "logs"
LOG_FILE = LOG_DIR / "sessions.jsonl"
TRACE_FILE = LOG_DIR / "trace.jsonl"
MAX_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_BACKUPS = 3
TRACE_MAX_BYTES = 10 * 1024 * 1024  # 10 MB
TRACE_MAX_BACKUPS = 5

_FORBIDDEN_KEYS = {"jpeg_b64", "image", "clipboard", "password", "api_key", "authorization", "token", "secret"}
_SECRET_RE = re.compile(
    r"(?:AIza[0-9A-Za-z\-_]{20,}|AQ\.[0-9A-Za-z\-_]{20,}|nvapi-[0-9A-Za-z\-_]{20,}|sk-[0-9A-Za-z\-_]{20,}|Bearer\s+[0-9A-Za-z\-_\.]{16,})",
    re.IGNORECASE,
)

current_trace_id: contextvars.ContextVar[str] = contextvars.ContextVar("winskydive_trace_id", default="sys")


def new_trace_id() -> str:
    return f"tr_{uuid.uuid4().hex[:8]}"


@contextlib.contextmanager
def trace_scope(trace_id: str | None = None) -> Iterator[str]:
    tid = trace_id or new_trace_id()
    tok = current_trace_id.set(tid)
    try:
        yield tid
    finally:
        current_trace_id.reset(tok)


def _scrub_string(value: str) -> str:
    if len(value) > 400 and ("base64" in value[:64].lower() or re.fullmatch(r"[A-Za-z0-9+/=\s]{200,}", value)):
        return f"[BASE64_OMITTED len={len(value)}]"
    scrubbed = _SECRET_RE.sub("[SECRET_REDACTED]", value)
    if len(scrubbed) > 1200:
        return scrubbed[:1200] + f"...(+{len(scrubbed) - 1200} chars)"
    return scrubbed


def _sanitize(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            k: "[REDACTED]" if str(k).lower() in _FORBIDDEN_KEYS else _sanitize(v)
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_sanitize(v) for v in obj]
    if isinstance(obj, str):
        return _scrub_string(obj)
    return obj


def _rotate_file(path: Path, max_bytes: int, max_backups: int) -> None:
    if not path.exists() or path.stat().st_size < max_bytes:
        return
    for i in range(max_backups, 0, -1):
        src = path.with_suffix(f"{path.suffix}.{i - 1}") if i > 1 else path
        dst = path.with_suffix(f"{path.suffix}.{i}")
        if src.exists():
            if dst.exists():
                dst.unlink()
            src.rename(dst)


class TraceLogger:
    """Unified rotating JSONL trace logger (10 MB × 5 files) across WinDriver, AgentCore, Live, and BrowserExt."""

    def __init__(
        self,
        log_file: Path | None = None,
        max_bytes: int = TRACE_MAX_BYTES,
        max_backups: int = TRACE_MAX_BACKUPS,
    ) -> None:
        self.log_file = log_file or TRACE_FILE
        self.max_bytes = max_bytes
        self.max_backups = max_backups
        self._lock = threading.Lock()

    def emit(
        self,
        *,
        component: str,
        event: str,
        level: str = "INFO",
        trace_id: str | None = None,
        elapsed_ms: float | None = None,
        data: dict[str, Any] | None = None,
        redacted: bool = False,
    ) -> None:
        record: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "trace_id": trace_id or current_trace_id.get(),
            "component": component,
            "level": level.upper(),
            "event": event,
        }
        if elapsed_ms is not None:
            record["elapsed_ms"] = round(float(elapsed_ms), 1)
        if redacted:
            record["data"] = {"redacted": True}
        elif data:
            record["data"] = _sanitize(data)
        else:
            record["data"] = {}

        line = json.dumps(record, ensure_ascii=False) + "\n"
        with self._lock:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            _rotate_file(self.log_file, self.max_bytes, self.max_backups)
            with self.log_file.open("a", encoding="utf-8") as fh:
                fh.write(line)


# Shared process-wide trace logger instance.
_default_trace = TraceLogger()


def trace_event(
    component: str,
    event: str,
    *,
    level: str = "INFO",
    trace_id: str | None = None,
    elapsed_ms: float | None = None,
    data: dict[str, Any] | None = None,
    redacted: bool = False,
) -> None:
    try:
        _default_trace.emit(
            component=component,
            event=event,
            level=level,
            trace_id=trace_id,
            elapsed_ms=elapsed_ms,
            data=data,
            redacted=redacted,
        )
    except Exception:
        pass


class SessionAuditLogger:
    """Rotating JSONL audit logger (5 MB × 3 files) — never logs raw images or redacted content."""

    def __init__(self, log_file: Path | None = None, max_bytes: int = MAX_BYTES, max_backups: int = MAX_BACKUPS) -> None:
        self.log_file = log_file or LOG_FILE
        self.max_bytes = max_bytes
        self.max_backups = max_backups
        self._lock = threading.Lock()

    def _rotate_if_needed(self) -> None:
        _rotate_file(self.log_file, self.max_bytes, self.max_backups)

    def log(
        self,
        *,
        gear: str,
        command: str,
        tools: list[str] | None = None,
        elapsed_ms: float = 0.0,
        status: str = "ok",
        error: str | None = None,
        redacted: bool = False,
        trace_id: str | None = None,
    ) -> None:
        record: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "gear": gear,
            "command": "[REDACTED]" if redacted else _scrub_string(command[:300]),
            "tools": _sanitize(tools or []),
            "elapsed_ms": round(elapsed_ms, 1),
            "status": status,
            "error": _scrub_string(error[:300]) if error else None,
        }
        if trace_id:
            record["trace_id"] = trace_id
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with self._lock:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            self._rotate_if_needed()
            with self.log_file.open("a", encoding="utf-8") as fh:
                fh.write(line)

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

LOG_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "WinSkydive" / "logs"
LOG_FILE = LOG_DIR / "sessions.jsonl"
MAX_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_BACKUPS = 3

_FORBIDDEN_KEYS = {"jpeg_b64", "image", "clipboard", "password", "api_key"}


def _sanitize(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            k: "[REDACTED]" if str(k).lower() in _FORBIDDEN_KEYS else _sanitize(v)
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_sanitize(v) for v in obj]
    return obj


class SessionAuditLogger:
    """Rotating JSONL audit logger (5 MB × 3 files) — never logs raw images or redacted content."""

    def __init__(self, log_file: Path | None = None, max_bytes: int = MAX_BYTES, max_backups: int = MAX_BACKUPS) -> None:
        self.log_file = log_file or LOG_FILE
        self.max_bytes = max_bytes
        self.max_backups = max_backups
        self._lock = threading.Lock()

    def _rotate_if_needed(self) -> None:
        if not self.log_file.exists():
            return
        if self.log_file.stat().st_size < self.max_bytes:
            return
        for i in range(self.max_backups, 0, -1):
            src = self.log_file.with_suffix(f".jsonl.{i - 1}") if i > 1 else self.log_file
            dst = self.log_file.with_suffix(f".jsonl.{i}")
            if src.exists():
                if dst.exists():
                    dst.unlink()
                src.rename(dst)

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
    ) -> None:
        record: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "gear": gear,
            "command": "[REDACTED]" if redacted else command[:300],
            "tools": _sanitize(tools or []),
            "elapsed_ms": round(elapsed_ms, 1),
            "status": status,
            "error": error[:300] if error else None,
        }
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with self._lock:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            self._rotate_if_needed()
            with self.log_file.open("a", encoding="utf-8") as fh:
                fh.write(line)

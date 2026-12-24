from __future__ import annotations

import asyncio
import os
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

_END_MARKER = "__WS_PS_DONE__"


@dataclass
class ShellOp:
    op_id: str
    command: str
    status: str = "running"  # running | completed | cancelled | error
    stdout: str = ""
    stderr: str = ""
    exit_code: int | None = None
    cwd: str = ""
    started_at: float = field(default_factory=time.monotonic)
    finished_at: float | None = None


class PersistentShell:
    """
    Persistent warm PowerShell session preserving cwd, env vars, and venv across calls.
    Supports synchronous fast-return (if <= timeout_s) and non-blocking async op_id polling.
    """

    def __init__(self, initial_cwd: str | None = None) -> None:
        self._cwd = initial_cwd or os.getcwd()
        self._env = os.environ.copy()
        self._ops: dict[str, ShellOp] = {}
        self._procs: dict[str, subprocess.Popen[str]] = {}
        self._lock = threading.Lock()

    @property
    def cwd(self) -> str:
        return self._cwd

    def _run_worker(self, op: ShellOp) -> None:
        wrapped = (
            f"Set-Location -LiteralPath '{self._cwd}'; "
            f"{op.command}; "
            f"$ec = if ($?) {{ 0 }} else {{ if ($LASTEXITCODE) {{ $LASTEXITCODE }} else {{ 1 }} }}; "
            f"Write-Output \"{_END_MARKER}|$ec|$(Get-Location)\""
        )
        try:
            creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            proc = subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", wrapped],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=self._env,
                creationflags=creation_flags,
            )
            with self._lock:
                self._procs[op.op_id] = proc
            out, err = proc.communicate()
            if op.status == "cancelled":
                return

            lines = (out or "").splitlines()
            exit_code = proc.returncode
            new_cwd = self._cwd
            kept: list[str] = []
            for ln in lines:
                if ln.startswith(_END_MARKER + "|"):
                    parts = ln.split("|", 2)
                    if len(parts) == 3:
                        try:
                            exit_code = int(parts[1])
                        except ValueError:
                            pass
                        if parts[2].strip() and os.path.isdir(parts[2].strip()):
                            new_cwd = parts[2].strip()
                else:
                    kept.append(ln)

            with self._lock:
                self._cwd = new_cwd
                op.stdout = "\n".join(kept)[-16000:]
                op.stderr = (err or "")[-8000:]
                op.exit_code = exit_code
                op.cwd = new_cwd
                op.status = "completed"
                op.finished_at = time.monotonic()
                self._procs.pop(op.op_id, None)
        except Exception as exc:
            with self._lock:
                op.stderr = str(exc)
                op.exit_code = -1
                op.status = "error"
                op.finished_at = time.monotonic()
                self._procs.pop(op.op_id, None)

    async def start(self, command: str, timeout_s: float = 3.0) -> dict[str, Any]:
        op_id = f"sh_{uuid.uuid4().hex[:8]}"
        op = ShellOp(op_id=op_id, command=command, cwd=self._cwd)
        with self._lock:
            self._ops[op_id] = op
        t = threading.Thread(target=self._run_worker, args=(op,), daemon=True, name=f"ps-{op_id}")
        t.start()

        deadline = time.monotonic() + max(0.1, timeout_s)
        while time.monotonic() < deadline:
            if op.status != "running":
                return {
                    "status": op.status,
                    "op_id": op_id,
                    "exit_code": op.exit_code,
                    "stdout": op.stdout,
                    "stderr": op.stderr,
                    "cwd": op.cwd,
                }
            await asyncio.sleep(0.05)

        return {"status": "running", "op_id": op_id, "cwd": self._cwd}

    def poll(self, op_id: str) -> dict[str, Any]:
        op = self._ops.get(op_id)
        if op is None:
            return {"status": "not_found", "op_id": op_id}
        return {
            "status": op.status,
            "op_id": op.op_id,
            "exit_code": op.exit_code,
            "stdout": op.stdout,
            "stderr": op.stderr,
            "cwd": op.cwd,
        }

    def cancel(self, op_id: str) -> dict[str, Any]:
        with self._lock:
            op = self._ops.get(op_id)
            proc = self._procs.pop(op_id, None)
            if op is None:
                return {"status": "not_found", "op_id": op_id}
            op.status = "cancelled"
            op.finished_at = time.monotonic()
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        return {"status": "cancelled", "op_id": op_id}

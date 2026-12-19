from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

_MAX_TEXT_FILE_BYTES = 5 * 1024 * 1024
_SKIP_DIRS = {".git", "node_modules", ".venv", "appdata", "bin", "obj", "__pycache__"}

_SHORTCUT_DIRS = {
    "desktop": lambda: Path.home() / "Desktop",
    "downloads": lambda: Path.home() / "Downloads",
    "documents": lambda: Path.home() / "Documents",
    "pictures": lambda: Path.home() / "Pictures",
    "videos": lambda: Path.home() / "Videos",
    "home": lambda: Path.home(),
    "~": lambda: Path.home(),
}


def resolve_user_path(raw_path: str) -> Path:
    s = (raw_path or "").strip()
    key = s.lower().rstrip("\\/")
    if key in _SHORTCUT_DIRS:
        return _SHORTCUT_DIRS[key]().resolve()
    if s.startswith(("~/", "~\\")):
        return (Path.home() / s[2:]).resolve()
    # Support "Desktop/foo.txt" etc.
    for prefix, factory in _SHORTCUT_DIRS.items():
        if prefix in ("~", "home"):
            continue
        if key.startswith(prefix + "/") or key.startswith(prefix + "\\"):
            rel = s[len(prefix) + 1 :]
            return (factory() / rel).resolve()
    return Path(os.path.expandvars(s)).expanduser().resolve()


async def fs_list(path: str, max_entries: int = 100) -> dict[str, Any]:
    target = resolve_user_path(path)
    if not target.exists():
        return {"ok": False, "error": f"PATH_NOT_FOUND: {target}"}
    if not target.is_dir():
        return {"ok": False, "error": f"NOT_A_DIRECTORY: {target}"}

    def _scan() -> dict[str, Any]:
        entries: list[dict[str, Any]] = []
        truncated = False
        safe_max = max(1, min(500, int(max_entries)))
        for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if len(entries) >= safe_max:
                truncated = True
                break
            try:
                stat = item.stat()
                entries.append(
                    {
                        "name": item.name,
                        "is_dir": item.is_dir(),
                        "size": 0 if item.is_dir() else stat.st_size,
                    }
                )
            except OSError:
                continue
        return {"ok": True, "path": str(target), "count": len(entries), "truncated": truncated, "entries": entries}

    return await asyncio.to_thread(_scan)


async def fs_read_text(path: str, max_chars: int = 6000) -> dict[str, Any]:
    target = resolve_user_path(path)
    if not target.exists():
        return {"ok": False, "error": f"PATH_NOT_FOUND: {target}"}
    if not target.is_file():
        return {"ok": False, "error": f"NOT_A_FILE: {target}"}

    def _read() -> dict[str, Any]:
        size = target.stat().st_size
        if size > _MAX_TEXT_FILE_BYTES:
            return {"ok": False, "error": f"FILE_TOO_LARGE ({size} bytes > 5 MB limit)"}
        raw = target.read_bytes()
        # Reject likely binary content cleanly (null byte check in first 4 KB).
        if b"\x00" in raw[:4096]:
            return {"ok": False, "error": "BINARY_FILE_NOT_SUPPORTED"}
        text = raw.decode("utf-8", errors="replace")
        safe_max = max(1, min(50_000, int(max_chars)))
        truncated = len(text) > safe_max
        return {
            "ok": True,
            "path": str(target),
            "size": size,
            "truncated": truncated,
            "text": text[:safe_max] if truncated else text,
        }

    return await asyncio.to_thread(_read)


async def fs_find(query: str, root: str = "~", max_results: int = 30) -> dict[str, Any]:
    q = (query or "").strip().lower()
    if not q:
        return {"ok": False, "error": "EMPTY_QUERY"}
    base = resolve_user_path(root)
    if not base.exists() or not base.is_dir():
        return {"ok": False, "error": f"INVALID_ROOT: {base}"}

    def _walk() -> dict[str, Any]:
        hits: list[str] = []
        safe_max = max(1, min(200, int(max_results)))
        visited_dirs = 0
        for dirpath, dirnames, filenames in os.walk(base):
            visited_dirs += 1
            if visited_dirs > 4000:
                break
            dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_DIRS]
            for fn in filenames:
                if q in fn.lower():
                    hits.append(os.path.join(dirpath, fn))
                    if len(hits) >= safe_max:
                        return {"ok": True, "root": str(base), "query": query, "count": len(hits), "matches": hits}
        return {"ok": True, "root": str(base), "query": query, "count": len(hits), "matches": hits}

    return await asyncio.to_thread(_walk)


async def shell_run(command: str, timeout_s: int = 15, cwd: str | None = None) -> dict[str, Any]:
    if not (command or "").strip():
        return {"ok": False, "error": "EMPTY_COMMAND"}
    work_dir = str(resolve_user_path(cwd)) if cwd else None
    safe_timeout = max(1, min(60, int(timeout_s)))

    proc = await asyncio.create_subprocess_exec(
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=work_dir,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=safe_timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return {"ok": False, "error": f"SHELL_TIMEOUT ({safe_timeout}s)"}

    stdout = stdout_b.decode("utf-8", errors="replace")[:6000]
    stderr = stderr_b.decode("utf-8", errors="replace")[:6000]
    return {
        "ok": proc.returncode == 0,
        "exit_code": proc.returncode,
        "stdout": stdout,
        "stderr": stderr,
    }

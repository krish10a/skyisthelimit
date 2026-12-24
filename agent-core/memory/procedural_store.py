from __future__ import annotations

import contextlib
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterator

DEFAULT_DB_PATH = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "WinSkydive" / "memory.db"

_SECRET_PATTERNS = re.compile(
    r"(?:AIza[0-9A-Za-z\-_]{20,}|AQ\.[0-9A-Za-z\-_]{20,}|nvapi-[0-9A-Za-z\-_]{20,}|"
    r"sk-[0-9A-Za-z\-_]{20,}|Bearer\s+[0-9A-Za-z\-_\.]{16,}|password\s*[:=]\s*\S+|"
    r"\b(?:\d[ -]*?){13,16}\b|[A-Za-z0-9+/=]{240,})",
    re.IGNORECASE,
)


def scrub_sensitive(text: str) -> tuple[str, bool]:
    """Return (scrubbed_text, had_redaction)."""
    if not text:
        return "", False
    if _SECRET_PATTERNS.search(text):
        return _SECRET_PATTERNS.sub("[REDACTED]", text), True
    return text, False


class ProceduralStore:
    """
    Lightweight local SQLite procedural memory (%LOCALAPPDATA%\\WinSkydive\\memory.db).
    Strict privacy scrubber rejects/redacts secrets, passwords, base64, and CC-like strings.
    """

    def __init__(self, db_path: Path = DEFAULT_DB_PATH) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path))
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS app_recipes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    app_name TEXT NOT NULL,
                    recipe_key TEXT NOT NULL,
                    hint TEXT NOT NULL,
                    success_count INTEGER DEFAULT 1,
                    updated_at REAL NOT NULL,
                    UNIQUE(app_name, recipe_key)
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS user_aliases (
                    alias TEXT PRIMARY KEY,
                    target TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS failure_workarounds (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    app_name TEXT NOT NULL,
                    error_sig TEXT NOT NULL,
                    workaround TEXT NOT NULL,
                    updated_at REAL NOT NULL,
                    UNIQUE(app_name, error_sig)
                )"""
            )

    def save_recipe(self, app_name: str, recipe_key: str, hint: str) -> bool:
        clean_hint, redacted = scrub_sensitive(hint)
        if redacted:
            return False  # Reject storing sensitive strings outright
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO app_recipes (app_name, recipe_key, hint, success_count, updated_at)
                   VALUES (?, ?, ?, 1, ?)
                   ON CONFLICT(app_name, recipe_key) DO UPDATE SET
                     hint=excluded.hint,
                     success_count=success_count+1,
                     updated_at=excluded.updated_at""",
                (app_name.lower(), recipe_key.lower(), clean_hint, time.time()),
            )
        return True

    def get_recipes(self, app_name: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            cur = conn.execute(
                "SELECT recipe_key, hint, success_count FROM app_recipes WHERE app_name=? ORDER BY success_count DESC",
                (app_name.lower(),),
            )
            return [{"recipe_key": r[0], "hint": r[1], "success_count": r[2]} for r in cur.fetchall()]

    def save_alias(self, alias: str, target: str) -> bool:
        clean_target, redacted = scrub_sensitive(target)
        if redacted:
            return False
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO user_aliases (alias, target, updated_at) VALUES (?, ?, ?)
                   ON CONFLICT(alias) DO UPDATE SET target=excluded.target, updated_at=excluded.updated_at""",
                (alias.lower(), clean_target, time.time()),
            )
        return True

    def get_alias(self, alias: str) -> str | None:
        with self._connect() as conn:
            cur = conn.execute("SELECT target FROM user_aliases WHERE alias=?", (alias.lower(),))
            row = cur.fetchone()
            return row[0] if row else None

    def clear_all(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM app_recipes")
            conn.execute("DELETE FROM user_aliases")
            conn.execute("DELETE FROM failure_workarounds")

    def stats(self) -> dict[str, int]:
        with self._connect() as conn:
            r = conn.execute("SELECT COUNT(*) FROM app_recipes").fetchone()[0]
            a = conn.execute("SELECT COUNT(*) FROM user_aliases").fetchone()[0]
            w = conn.execute("SELECT COUNT(*) FROM failure_workarounds").fetchone()[0]
        return {"app_recipes": r, "user_aliases": a, "failure_workarounds": w}

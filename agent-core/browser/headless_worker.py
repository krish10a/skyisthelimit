from __future__ import annotations

import html.parser
import urllib.request
from typing import Any


class _TextExtractor(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip = False
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "noscript"):
            self._skip = True

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript"):
            self._skip = False

    def handle_data(self, data: str) -> None:
        if not self._skip:
            txt = data.strip()
            if txt:
                self.parts.append(txt)


def browser_bg_fetch(url: str, *, max_chars: int = 8000, timeout_s: float = 10.0) -> dict[str, Any]:
    """
    Silent background web fetch (does NOT touch user's cursor or active browser tabs).
    Uses stdlib HTTP + HTML text extraction (Playwright headless hook optional if installed).
    """
    if not url.lower().startswith(("http://", "https://")):
        return {"ok": False, "error": "INVALID_URL_SCHEME"}
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "WinSkydive/3.0"})
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read(200_000).decode("utf-8", errors="replace")
            status = getattr(resp, "status", 200)
        parser = _TextExtractor()
        parser.feed(raw)
        text = " ".join(parser.parts)
        return {
            "ok": True,
            "mode": "stdlib_http",
            "url": url,
            "status": status,
            "text": text[:max_chars],
            "truncated": len(text) > max_chars,
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200], "url": url}

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from config import Config

# Polite prefixes inspired by Sky is the Limit's app/commands.js
_PREFIX_RE = re.compile(
    r"^(?:hey,?\s+)?(?:win\s*skydive|skydive),?\s+|^(?:please,?\s+)?(?:can|could)\s+you\s+|^please,?\s+",
    re.IGNORECASE,
)

# Any compound / multi-step / prompt cue forces immediate fallthrough to Gear 1 (gemini-live-1).
_COMPOUND_RE = re.compile(
    r"\b(?:and|then|after|ask|tell|search|find|write|type|send|explain|summarize|draft|reply|click|message|email)\b|,",
    re.IGNORECASE,
)

_OPEN_APP_RE = re.compile(
    r"^(?:open|launch|start|switch\s+to|focus)\s+(?:up\s+)?(?:(?:my|the)\s+)?([a-z0-9][a-z0-9 .+\-]{0,40}?)(?:\s+(?:app|window))?$",
    re.IGNORECASE,
)

_FORCE_CLOSE_APP_RE = re.compile(
    r"^(?:force\s+close|force\s+quit|kill)\s+(?:the\s+)?([a-z0-9][a-z0-9 .+\-]{0,40}?)(?:\s+(?:app|window))?$",
    re.IGNORECASE,
)

_CLOSE_APP_RE = re.compile(
    r"^(?:close|quit|exit|shut\s+down)\s+(?:the\s+)?([a-z0-9][a-z0-9 .+\-]{0,40}?)(?:\s+(?:app|window))?$",
    re.IGNORECASE,
)

_CLOSE_ACTIVE_RE = re.compile(
    r"^(?:close|quit|exit)\s+(?:this|active|current)(?:\s+window)?$",
    re.IGNORECASE,
)

_OPEN_NEW_TAB_RE = re.compile(
    r"^(?:open|launch|go\s+to)\s+(?:the\s+)?([a-z0-9]+)(?:\s+in\s+(?:a\s+)?new\s+tab)?$",
    re.IGNORECASE,
)

_LIST_WINDOWS_RE = re.compile(r"^(?:list|show)\s+(?:open\s+)?windows$", re.IGNORECASE)
_LIST_TABS_RE = re.compile(r"^(?:list|show)\s+(?:open\s+)?(?:browser\s+)?tabs$", re.IGNORECASE)

# Milestone 5: Zero-LLM instant media/volume routes
_MEDIA_ROUTES: list[tuple[re.Pattern[str], str, int, str]] = [
    (re.compile(r"^(?:pause|play|pause\s+music|resume\s+music|play\s+music|toggle\s+music)$", re.IGNORECASE), "play_pause", 1, "toggle play/pause"),
    (re.compile(r"^(?:next\s+song|next\s+track|skip\s+track|skip\s+song)$", re.IGNORECASE), "next", 1, "next track"),
    (re.compile(r"^(?:previous\s+track|previous\s+song|prev\s+track)$", re.IGNORECASE), "prev", 1, "previous track"),
    (re.compile(r"^(?:mute|unmute|toggle\s+mute)$", re.IGNORECASE), "mute", 1, "toggle mute"),
    (re.compile(r"^(?:volume\s+up|turn\s+up\s+the\s+volume|louder)$", re.IGNORECASE), "volume_up", 3, "volume up"),
    (re.compile(r"^(?:volume\s+down|turn\s+down\s+the\s+volume|quieter)$", re.IGNORECASE), "volume_down", 3, "volume down"),
]


@dataclass(frozen=True)
class LocalRoute:
    tool: str
    args: dict[str, Any]
    description: str


class LocalRouter:
    """Gear 0 deterministic local router (<250 ms, zero LLM calls)."""

    def __init__(self, config: Config) -> None:
        self.config = config

    def _clean(self, raw: str) -> str:
        text = raw.strip()
        text = re.sub(r"[.!?]+$", "", text).strip()
        text = re.sub(r"\s+", " ", text)
        # Strip polite prefixes repeatedly if stacked ("hey winskydive, could you please ...")
        for _ in range(4):
            new_text = _PREFIX_RE.sub("", text).strip()
            if new_text == text:
                break
            text = new_text
        text = re.sub(r",?\s+please$", "", text, flags=re.IGNORECASE).strip()
        return text

    def route(self, user_text: str) -> LocalRoute | None:
        """Return a deterministic LocalRoute, or None to fall through to Gear 1."""
        cleaned = self._clean(user_text)
        if not cleaned:
            return None

        # Multi-step or prompt commands always go to Gear 1.
        if _COMPOUND_RE.search(cleaned):
            return None

        if _LIST_WINDOWS_RE.match(cleaned):
            return LocalRoute(
                tool="window_list",
                args={},
                description="list open windows",
            )

        if _LIST_TABS_RE.match(cleaned):
            return LocalRoute(
                tool="browser_list_tabs",
                args={},
                description="list browser tabs",
            )

        for pat, media_action, steps, desc in _MEDIA_ROUTES:
            if pat.match(cleaned):
                return LocalRoute(
                    tool="system_media",
                    args={"action": media_action, "steps": steps},
                    description=desc,
                )

        # Pure URL shortcut navigation (e.g., "open gemini", "open gemini in a new tab")
        tab_match = _OPEN_NEW_TAB_RE.match(cleaned)
        if tab_match:
            target_key = tab_match.group(1).strip().lower()
            if target_key in self.config.shortcut_urls:
                url = self.config.shortcut_urls[target_key]
                return LocalRoute(
                    tool="browser_open_tab",
                    args={"url": url, "active": True, "wait_for_load": True},
                    description=f"open {target_key} ({url})",
                )

        # Single-intent active window close (e.g., "close this window", "close active window")
        if _CLOSE_ACTIVE_RE.match(cleaned):
            return LocalRoute(
                tool="app_close",
                args={"query": "active", "force": False},
                description="close active window",
            )

        # Single-intent force close (e.g., "force close Notepad") -> routed through Tier 2 guardrail
        fclose_match = _FORCE_CLOSE_APP_RE.match(cleaned)
        if fclose_match:
            query = fclose_match.group(1).strip()
            if query.lower() in ("this", "active", "current"):
                query = "active"
            return LocalRoute(
                tool="app_close",
                args={"query": query, "force": True},
                description=f"force close {query}",
            )

        # Single-intent graceful close (e.g., "close WhatsApp", "quit Notepad", "exit Chrome")
        close_match = _CLOSE_APP_RE.match(cleaned)
        if close_match:
            query = close_match.group(1).strip()
            # Exclude "close tab" / "close browser tab" so those fall through to browser control
            if "tab" in query.lower():
                return None
            return LocalRoute(
                tool="app_close",
                args={"query": query, "force": False},
                description=f"close {query}",
            )

        # Single-intent app launch/focus (e.g., "open WhatsApp", "switch to VS Code")
        app_match = _OPEN_APP_RE.match(cleaned)
        if app_match:
            query = app_match.group(1).strip()
            # Guard against stray "in new tab" phrases falling into app launcher.
            if "new tab" in query.lower():
                return None
            return LocalRoute(
                tool="app_launch_or_focus",
                args={"query": query},
                description=f"launch or focus {query}",
            )

        return None

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from enum import IntEnum
from typing import Any
from urllib.parse import urlparse

from config import Config

COMMIT_LABEL_RE = re.compile(
    r"\b(send|submit|delete|remove|pay|buy|purchase|checkout|order|post|publish|transfer|confirm payment|format|erase)\b",
    re.IGNORECASE,
)


def compute_approval_token(tool_name: str, args: dict[str, Any], state_id: str = "") -> str:
    canonical = json.dumps(args or {}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    raw = f"{tool_name}|{canonical}|{state_id}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()

# Tier 3 hard-blocked destructive shell patterns (never execute even with confirmation).
DESTRUCTIVE_SHELL_RE = re.compile(
    r"(?:"
    r"\b(?:format-volume|clear-disk|bcdedit|stop-computer|restart-computer)\b|"
    r"\breg\s+delete\s+hklm\b|"
    r"\b(?:remove-item|rm|del|rd|rmdir)\b[^\n;]*(?:\b[a-z]:\\(?:\s|$|['\"])|\bwindows\b|\bsystem32\b)|"
    r"\b(?:irm|invoke-restmethod|iwr|invoke-webrequest|curl)\b[^\n]*\|\s*(?:iex|invoke-expression)\b"
    r")",
    re.IGNORECASE,
)

# Tiny explicit read-only PowerShell allowlist (Tier 1).
SAFE_READONLY_SHELL_RE = re.compile(
    r"^\s*(?:get-date|whoami|hostname|pwd|get-location)\s*$",
    re.IGNORECASE,
)


class ActionTier(IntEnum):
    TIER_1_ALLOW = 1
    TIER_2_CONFIRM = 2
    TIER_3_BLOCK = 3


@dataclass(frozen=True)
class GuardrailDecision:
    tier: ActionTier
    reason: str
    summary: str


class Guardrails:
    """3-Tier action safety classifier with privacy blacklist enforcement."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self._approved_tokens: set[str] = set()

    def issue_approval_token(self, tool_name: str, args: dict[str, Any], state_id: str = "") -> str:
        tok = compute_approval_token(tool_name, args, state_id)
        self._approved_tokens.add(tok)
        return tok

    def consume_approval_token(self, token: str, tool_name: str, args: dict[str, Any], state_id: str = "") -> bool:
        expected = compute_approval_token(tool_name, args, state_id)
        if token != expected or token not in self._approved_tokens:
            return False
        self._approved_tokens.discard(token)
        return True

    def is_destructive_label(self, label: str) -> bool:
        return bool(label and COMMIT_LABEL_RE.search(label))

    def _extract_host(self, url: str) -> str:
        if not url:
            return ""
        try:
            return (urlparse(url).hostname or "").lower()
        except Exception:
            return ""

    def _host_matches(self, host: str, patterns: tuple[str, ...]) -> bool:
        if not host:
            return False
        for p in patterns:
            pl = p.lower()
            if host == pl or host.endswith("." + pl) or pl in host:
                return True
        return False

    def is_blocked_url(self, url: str) -> bool:
        if not url:
            return False
        lower = url.lower()
        if any(lower.startswith(pref) for pref in self.config.privacy_blocked_prefixes):
            return True
        host = self._extract_host(url)
        return self._host_matches(host, self.config.privacy_blocked_domains)

    def is_blocked_process(self, name: str) -> bool:
        lower = (name or "").lower()
        return any(proc in lower for proc in self.config.privacy_blocked_processes)

    def classify(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        current_url: str = "",
        target_label: str = "",
    ) -> GuardrailDecision:
        url = str(args.get("url") or current_url or "")
        host = self._extract_host(url)

        # Tier 3: Privacy domain/process blacklist (always blocked).
        if tool_name in ("browser_dom_snapshot", "browser_act", "browser_wait_ready") and self.is_blocked_url(url):
            return GuardrailDecision(
                tier=ActionTier.TIER_3_BLOCK,
                reason="BLOCKED_PRIVACY_DOMAIN",
                summary=f"Refused {tool_name} on protected URL: {url}",
            )

        if tool_name in ("app_launch_or_focus", "window_focus"):
            query = str(args.get("query") or "")
            if self.is_blocked_process(query):
                return GuardrailDecision(
                    tier=ActionTier.TIER_3_BLOCK,
                    reason="BLOCKED_PRIVACY_PROCESS",
                    summary=f"Refused {tool_name} on protected app: {query}",
                )

        if tool_name in ("app_close", "window_close"):
            force = bool(args.get("force", False))
            target = str(args.get("query") or args.get("hwnd") or "active window")
            if force:
                return GuardrailDecision(
                    tier=ActionTier.TIER_2_CONFIRM,
                    reason="FORCE_CLOSE_APP",
                    summary=f"Force close '{target}' (unsaved changes may be lost)",
                )
            return GuardrailDecision(
                tier=ActionTier.TIER_1_ALLOW,
                reason="GRACEFUL_CLOSE_APP",
                summary=f"{tool_name}({target})",
            )

        # Tier 1: Pure read/navigation/app-focus/file-read/media actions.
        if tool_name in (
            "app_launch_or_focus",
            "window_list",
            "window_focus",
            "browser_list_tabs",
            "browser_open_tab",
            "browser_focus_tab",
            "browser_dom_snapshot",
            "browser_wait_ready",
            "fs_list",
            "fs_read_text",
            "fs_find",
            "system_media",
            "clipboard_get",
        ):
            return GuardrailDecision(
                tier=ActionTier.TIER_1_ALLOW,
                reason="READ_OR_NAV",
                summary=f"{tool_name}({args})",
            )

        # Milestone 5: Shell execution (Tier 3 hard-block destructive, Tier 2 confirm otherwise).
        if tool_name == "shell_run":
            cmd = str(args.get("command") or "")
            if DESTRUCTIVE_SHELL_RE.search(cmd):
                return GuardrailDecision(
                    tier=ActionTier.TIER_3_BLOCK,
                    reason="BLOCKED_DESTRUCTIVE_SHELL",
                    summary=f"Hard-blocked destructive command: {cmd[:100]}",
                )
            if SAFE_READONLY_SHELL_RE.match(cmd):
                return GuardrailDecision(
                    tier=ActionTier.TIER_1_ALLOW,
                    reason="SAFE_READONLY_SHELL",
                    summary=f"shell_run({cmd})",
                )
            return GuardrailDecision(
                tier=ActionTier.TIER_2_CONFIRM,
                reason="SHELL_EXEC_CONFIRM",
                summary=f"Run PowerShell: {cmd[:100]}",
            )

        if tool_name == "clipboard_set":
            return GuardrailDecision(
                tier=ActionTier.TIER_2_CONFIRM,
                reason="CLIPBOARD_WRITE",
                summary=f"Overwrite clipboard ({len(str(args.get('text', '')))} chars)",
            )

        # MCP tools: Tier 1 for read/list/get/search, Tier 2 for write/mutating tools.
        if tool_name.startswith("mcp_"):
            lower_name = tool_name.lower()
            if any(k in lower_name for k in ("read", "list", "get", "search", "find", "stat", "query")):
                return GuardrailDecision(
                    tier=ActionTier.TIER_1_ALLOW,
                    reason="MCP_READ",
                    summary=f"{tool_name}({args})",
                )
            return GuardrailDecision(
                tier=ActionTier.TIER_2_CONFIRM,
                reason="MCP_WRITE",
                summary=f"Execute MCP tool {tool_name}({args})",
            )

        # Browser actuation classification.
        if tool_name == "browser_act":
            action = str(args.get("action") or "").lower()
            enter = bool(args.get("enter"))
            text = str(args.get("text") or "")
            is_ai_safe = self._host_matches(host, self.config.ai_prompt_safelist_domains)
            is_messaging = self._host_matches(host, self.config.messaging_confirm_domains)

            # Tier 2: Submitting messages/emails on messaging platforms.
            if is_messaging and (enter or action == "press_enter"):
                return GuardrailDecision(
                    tier=ActionTier.TIER_2_CONFIRM,
                    reason="MESSAGING_SUBMIT",
                    summary=f"Send message on {host}: {text[:80]!r}",
                )

            # Tier 2: Clicking high-impact commit buttons (unless on AI safe-list).
            if action == "click" and target_label and COMMIT_LABEL_RE.search(target_label) and not is_ai_safe:
                return GuardrailDecision(
                    tier=ActionTier.TIER_2_CONFIRM,
                    reason="DESTRUCTIVE_OR_COMMIT_CLICK",
                    summary=f"Click '{target_label}' on {host or 'current page'}",
                )

            # Tier 2: Submitting via enter on unknown/non-AI-safelist domains (like Gmail/WhatsApp/forms).
            if (enter or action == "press_enter") and not is_ai_safe:
                return GuardrailDecision(
                    tier=ActionTier.TIER_2_CONFIRM,
                    reason="FORM_SUBMIT_CONFIRM",
                    summary=f"Submit input on {host or 'current page'}: {text[:80]!r}",
                )

            return GuardrailDecision(
                tier=ActionTier.TIER_1_ALLOW,
                reason="AI_SAFELIST" if is_ai_safe else "SAFE_INTERACT",
                summary=f"browser_act({action}) on {host or 'current page'}",
            )

        # Milestone 3: Physical / Vision Input Classification
        if tool_name in ("input_click_phys", "input_click_norm", "vision_click"):
            label = str(target_label or args.get("target") or "")
            if label and COMMIT_LABEL_RE.search(label):
                return GuardrailDecision(
                    tier=ActionTier.TIER_2_CONFIRM,
                    reason="DESTRUCTIVE_OR_COMMIT_CLICK",
                    summary=f"Click '{label}' via {tool_name}",
                )
            return GuardrailDecision(
                tier=ActionTier.TIER_1_ALLOW,
                reason="SAFE_CLICK",
                summary=f"{tool_name}({label or args})",
            )

        if tool_name == "input_type_text":
            target_proc = (current_url or target_label or "").lower()
            is_sensitive_app = any(
                k in target_proc for k in ("whatsapp", "telegram", "slack", "discord", "mail", "powershell", "cmd", "terminal")
            )
            if args.get("enter") and is_sensitive_app:
                return GuardrailDecision(
                    tier=ActionTier.TIER_2_CONFIRM,
                    reason="MESSAGING_OR_TERMINAL_SUBMIT",
                    summary=f"Type & submit in {target_proc or 'active app'}: {str(args.get('text', ''))[:60]!r}",
                )
            return GuardrailDecision(
                tier=ActionTier.TIER_1_ALLOW,
                reason="SAFE_TYPE",
                summary=f"input_type_text({len(str(args.get('text', '')))} chars)",
            )

        if tool_name == "input_key_combo":
            keys = [str(k).lower() for k in (args.get("keys") or [])]
            if "delete" in keys or ("alt" in keys and "f4" in keys):
                return GuardrailDecision(
                    tier=ActionTier.TIER_2_CONFIRM,
                    reason="HIGH_IMPACT_SHORTCUT",
                    summary=f"Send shortcut {'+'.join(keys)}",
                )
            return GuardrailDecision(
                tier=ActionTier.TIER_1_ALLOW,
                reason="SAFE_SHORTCUT",
                summary=f"input_key_combo({keys})",
            )

        return GuardrailDecision(
            tier=ActionTier.TIER_1_ALLOW,
            reason="DEFAULT_ALLOW",
            summary=f"{tool_name}({args})",
        )

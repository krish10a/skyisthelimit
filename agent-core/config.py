from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(REPO_ROOT / ".env")


@dataclass(frozen=True)
class Config:
    gemini_api_key: str = field(default_factory=lambda: os.getenv("GEMINI_API_KEY", "").strip())
    gemini_live_model: str = field(
        default_factory=lambda: os.getenv("GEMINI_LIVE_MODEL", "gemini-live-1").strip() or "gemini-live-1"
    )
    gemini_planner_model: str = field(
        default_factory=lambda: os.getenv("GEMINI_PLANNER_MODEL", "gemini-3.5-flash-lite").strip()
        or "gemini-3.5-flash-lite"
    )
    gemini_verify_model: str = field(
        default_factory=lambda: os.getenv("GEMINI_VERIFY_MODEL", "gemini-3.5-flash-lite").strip()
        or "gemini-3.5-flash-lite"
    )
    grounder_provider: str = field(
        default_factory=lambda: os.getenv("GROUNDER_PROVIDER", "gemini").strip().lower() or "gemini"
    )
    nvidia_api_key: str = field(default_factory=lambda: os.getenv("NVIDIA_API_KEY", "").strip())
    nvidia_base_url: str = field(
        default_factory=lambda: os.getenv("NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1/chat/completions").strip()
        or "https://integrate.api.nvidia.com/v1/chat/completions"
    )
    nvidia_grounder_model: str = field(
        default_factory=lambda: os.getenv("NVIDIA_GROUNDER_MODEL", "qwen/qwen4-35b-a3b").strip()
        or "qwen/qwen4-35b-a3b"
    )
    grounder_fallback_model: str = field(
        default_factory=lambda: os.getenv("GROUNDER_FALLBACK_MODEL", "gemini-3.5-flash-lite").strip()
        or "gemini-3.5-flash-lite"
    )
    voice_stt_preset: str = field(
        default_factory=lambda: os.getenv("VOICE_STT_PRESET", "moonshine_tiny").strip() or "moonshine_tiny"
    )
    voice_mode_default: str = field(
        default_factory=lambda: os.getenv("VOICE_MODE_DEFAULT", "live").strip().lower() or "live"
    )
    always_live_on_boot: bool = field(
        default_factory=lambda: os.getenv("ALWAYS_LIVE_ON_BOOT", "true").strip().lower() not in ("0", "false", "no")
    )
    idle_sleep_seconds: float = field(
        default_factory=lambda: max(3.0, min(120.0, float(os.getenv("IDLE_SLEEP_SECONDS", "20"))))
    )
    wake_word_enabled: bool = field(
        default_factory=lambda: os.getenv("WAKE_WORD_ENABLED", "true").strip().lower() not in ("0", "false", "no")
    )
    wake_phrases: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            p.strip().lower()
            for p in os.getenv("WAKE_PHRASES", "hey sky,hey skydive,hey skye,hi sky,ok sky").split(",")
            if p.strip()
        )
    )
    vad_eos_ms: int = field(
        default_factory=lambda: int(os.getenv("VAD_EOS_MS", "520"))
    )
    voice_echo_gate: bool = field(
        default_factory=lambda: os.getenv("VOICE_ECHO_GATE", "true").strip().lower() not in ("0", "false", "no")
    )
    show_reticles: bool = field(
        default_factory=lambda: os.getenv("SHOW_RETICLES", "true").strip().lower() not in ("0", "false", "no")
    )
    windriver_ws_url: str = field(
        default_factory=lambda: os.getenv("WINDRIVER_WS_URL", "ws://127.0.0.1:18789").strip()
    )
    browser_ws_host: str = field(
        default_factory=lambda: os.getenv("BROWSER_WS_HOST", "127.0.0.1").strip()
    )
    browser_ws_port: int = field(
        default_factory=lambda: int(os.getenv("BROWSER_WS_PORT", "18790"))
    )
    rpc_timeout_s: float = field(
        default_factory=lambda: float(os.getenv("RPC_TIMEOUT_S", "15.0"))
    )
    browser_wait_ready_ms: int = field(
        default_factory=lambda: int(os.getenv("BROWSER_WAIT_READY_MS", "8000"))
    )
    live_connect_timeout_s: float = field(
        default_factory=lambda: float(os.getenv("LIVE_CONNECT_TIMEOUT_S", "15.0"))
    )

    # Privacy blacklist (Tier 3 — always blocked)
    privacy_blocked_prefixes: tuple[str, ...] = (
        "chrome://",
        "edge://",
        "brave://",
        "chrome-extension://",
        "about:",
    )
    privacy_blocked_domains: tuple[str, ...] = (
        "vault.bitwarden.com",
        "1password.com",
        "my.1password.com",
        "lastpass.com",
        "onlinesbi.sbi",
        "hdfcbank.com",
        "icicibank.com",
        "axisbank.com",
        "netbanking",
        "paypal.com",
        "stripe.com",
    )
    privacy_blocked_processes: tuple[str, ...] = (
        "keepass",
        "bitwarden",
        "1password",
    )

    # AI assistant domains where typing+submitting prompts is auto-allowed (Tier 1)
    ai_prompt_safelist_domains: tuple[str, ...] = (
        "gemini.google.com",
        "chatgpt.com",
        "chat.openai.com",
        "claude.ai",
        "perplexity.ai",
    )

    # Messaging/email domains where typing+submitting requires Tier 2 confirmation
    messaging_confirm_domains: tuple[str, ...] = (
        "web.whatsapp.com",
        "mail.google.com",
        "outlook.live.com",
        "outlook.office.com",
        "app.slack.com",
        "discord.com",
        "web.telegram.org",
    )

    # Common single-intent shortcut URLs for Gear 0
    shortcut_urls: dict[str, str] = field(
        default_factory=lambda: {
            "gemini": "https://gemini.google.com/app",
            "youtube": "https://www.youtube.com",
            "github": "https://github.com",
            "gmail": "https://mail.google.com",
            "chatgpt": "https://chatgpt.com",
        }
    )


def load_config() -> Config:
    return Config()

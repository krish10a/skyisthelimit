from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ProviderState:
    name: str
    kind: str  # gemini | openai_compat | ollama
    model: str
    base_url: str = ""
    api_key: str = ""
    failures: int = 0
    cooldown_until: float = 0.0

    @property
    def is_available(self) -> bool:
        return time.monotonic() >= self.cooldown_until


class ProviderRouter:
    """
    Ordered multi-provider failover router with per-provider circuit breakers:
      1. Gemini (comma-separated GEMINI_API_KEYS rotation on 429/1011)
      2. OpenAI-compatible remote (OPENAI_API_KEY / OPENROUTER_API_KEY)
      3. Local OpenAI-compatible (Ollama 127.0.0.1:11434/v1)
    """

    def __init__(self, *, cooldown_s: float = 300.0, max_failures: int = 2) -> None:
        self.cooldown_s = cooldown_s
        self.max_failures = max_failures
        self.providers: list[ProviderState] = self._build_default_chain()

    def _build_default_chain(self) -> list[ProviderState]:
        chain: list[ProviderState] = []
        raw_keys = os.getenv("GEMINI_API_KEYS", "") or os.getenv("GEMINI_API_KEY", "")
        gemini_keys = [k.strip() for k in raw_keys.split(",") if k.strip()]
        g_model = os.getenv("GEMINI_PLANNER_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
        for i, key in enumerate(gemini_keys):
            chain.append(ProviderState(name=f"gemini#{i + 1}", kind="gemini", model=g_model, api_key=key))

        openai_key = os.getenv("OPENAI_API_KEY", "").strip()
        if openai_key:
            chain.append(ProviderState(
                name="openai",
                kind="openai_compat",
                model=os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip(),
                base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip(),
                api_key=openai_key,
            ))

        or_key = os.getenv("OPENROUTER_API_KEY", "").strip()
        if or_key:
            chain.append(ProviderState(
                name="openrouter",
                kind="openai_compat",
                model=os.getenv("OPENROUTER_MODEL", "google/gemini-2.5-flash").strip(),
                base_url="https://openrouter.ai/api/v1",
                api_key=or_key,
            ))

        ollama_url = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1").strip()
        if ollama_url:
            chain.append(ProviderState(
                name="ollama_local",
                kind="ollama",
                model=os.getenv("OLLAMA_MODEL", "qwen2.5:3b").strip(),
                base_url=ollama_url,
            ))
        return chain

    def get_active_provider(self) -> ProviderState | None:
        for p in self.providers:
            if p.is_available:
                return p
        return None

    def record_success(self, name: str) -> None:
        for p in self.providers:
            if p.name == name:
                p.failures = 0
                p.cooldown_until = 0.0
                return

    def record_failure(self, name: str, *, fatal_quota: bool = False) -> None:
        for p in self.providers:
            if p.name == name:
                p.failures += 1
                if fatal_quota or p.failures >= self.max_failures:
                    p.cooldown_until = time.monotonic() + self.cooldown_s
                return

    def status_summary(self) -> list[dict[str, Any]]:
        return [
            {
                "name": p.name,
                "kind": p.kind,
                "model": p.model,
                "available": p.is_available,
                "failures": p.failures,
            }
            for p in self.providers
        ]

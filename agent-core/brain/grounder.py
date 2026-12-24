from __future__ import annotations

import base64
import json
import logging
import re
import time
from typing import Any

import httpx
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from config import Config
from llm.provider_router import ProviderRouter
from vision.som_grounder import LazySomGrounder

logger = logging.getLogger(__name__)

_JSON_BLOCK_RE = re.compile(r"\{[\s\S]*\}")
_BRACKET_NUMS_RE = re.compile(r"\[\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)(?:\s*,\s*(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?))?\s*\]")


class GroundingResult(BaseModel):
    found: bool
    x: int = 0
    y: int = 0
    phys_x: int = 0
    phys_y: int = 0
    confidence: float = 0.0
    label: str = ""
    provider: str = ""
    reason: str = ""


class _GeminiGroundingSchema(BaseModel):
    found: bool = Field(description="Whether the requested UI element is visible.")
    x: int = Field(default=0, ge=0, le=1000, description="Normalized horizontal center 0..1000.")
    y: int = Field(default=0, ge=0, le=1000, description="Normalized vertical center 0..1000.")
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    label: str = Field(default="")
    reason: str = Field(default="")


def project_norm_to_physical(norm_x: float, norm_y: float, capture_rect: dict[str, Any]) -> tuple[int, int]:
    """Project normalized 0..1000 coordinates into absolute physical virtual-screen pixels."""
    left = int(capture_rect.get("left", 0))
    top = int(capture_rect.get("top", 0))
    width = max(1, int(capture_rect.get("width", 1)))
    height = max(1, int(capture_rect.get("height", 1)))

    nx = max(0.0, min(1000.0, float(norm_x)))
    ny = max(0.0, min(1000.0, float(norm_y)))

    px = left + int(round((nx / 1000.0) * width))
    py = top + int(round((ny / 1000.0) * height))
    return px, py


def parse_grounding_payload(raw_text: str, capture_rect: dict[str, Any], provider: str) -> GroundingResult:
    text = (raw_text or "").strip()
    m = _JSON_BLOCK_RE.search(text)
    if m:
        try:
            data = json.loads(m.group(0))
            if isinstance(data, dict):
                if data.get("found") is False:
                    return GroundingResult(
                        found=False,
                        provider=provider,
                        reason=str(data.get("reason") or "NOT_FOUND"),
                    )

                if "x" in data and "y" in data:
                    nx = max(0, min(1000, int(round(float(data["x"])))))
                    ny = max(0, min(1000, int(round(float(data["y"])))))
                    px, py = project_norm_to_physical(nx, ny, capture_rect)
                    return GroundingResult(
                        found=True,
                        x=nx,
                        y=ny,
                        phys_x=px,
                        phys_y=py,
                        confidence=float(data.get("confidence", 0.85)),
                        label=str(data.get("label", "")),
                        provider=provider,
                    )

                for key in ("bbox", "box", "point"):
                    arr = data.get(key)
                    if isinstance(arr, list) and len(arr) >= 2:
                        if len(arr) >= 4:
                            nx = max(0, min(1000, int(round((float(arr[0]) + float(arr[2])) / 2.0))))
                            ny = max(0, min(1000, int(round((float(arr[1]) + float(arr[3])) / 2.0))))
                        else:
                            nx = max(0, min(1000, int(round(float(arr[0])))))
                            ny = max(0, min(1000, int(round(float(arr[1])))))
                        px, py = project_norm_to_physical(nx, ny, capture_rect)
                        return GroundingResult(
                            found=True,
                            x=nx,
                            y=ny,
                            phys_x=px,
                            phys_y=py,
                            confidence=float(data.get("confidence", 0.8)),
                            label=str(data.get("label", "")),
                            provider=provider,
                        )
        except Exception:
            pass

    bm = _BRACKET_NUMS_RE.search(text)
    if bm:
        vals = [float(v) for v in bm.groups() if v is not None]
        if len(vals) == 4:
            nx = max(0, min(1000, int(round((vals[0] + vals[2]) / 2.0))))
            ny = max(0, min(1000, int(round((vals[1] + vals[3]) / 2.0))))
        else:
            nx = max(0, min(1000, int(round(vals[0]))))
            ny = max(0, min(1000, int(round(vals[1]))))
        px, py = project_norm_to_physical(nx, ny, capture_rect)
        return GroundingResult(found=True, x=nx, y=ny, phys_x=px, phys_y=py, confidence=0.75, provider=provider)

    return GroundingResult(found=False, provider=provider, reason="UNPARSEABLE_RESPONSE")


class _ProviderCircuitBreaker:
    """Skips a provider for cooldown_s after max_failures consecutive errors/timeouts."""

    def __init__(self, max_failures: int = 2, cooldown_s: float = 300.0) -> None:
        self.max_failures = max_failures
        self.cooldown_s = cooldown_s
        self._failures: dict[str, int] = {}
        self._open_until: dict[str, float] = {}

    def is_open(self, provider: str) -> bool:
        until = self._open_until.get(provider, 0.0)
        if until and time.monotonic() < until:
            return True
        if until:
            self._open_until.pop(provider, None)
            self._failures[provider] = 0
        return False

    def record_success(self, provider: str) -> None:
        self._failures[provider] = 0
        self._open_until.pop(provider, None)

    def record_failure(self, provider: str) -> None:
        cnt = self._failures.get(provider, 0) + 1
        self._failures[provider] = cnt
        if cnt >= self.max_failures:
            self._open_until[provider] = time.monotonic() + self.cooldown_s
            logger.warning("Circuit breaker OPEN for grounder provider=%s (cooldown=%.0fs)", provider, self.cooldown_s)


class VisionGrounder:
    """
    Rung 3 Specialist Pixel Grounder (v1.2.0):
      - Default primary: Gemini (gemini-3.5-flash-lite) — fast & 0px accurate
      - Optional fallback: NVIDIA Integrate (qwen/qwen4-35b-a3b, 8.0s timeout)
      - Set GROUNDER_PROVIDER=nvidia to flip order; protected by 2-strike 300s circuit breaker.
    """

    def __init__(self, config: Config) -> None:
        self.config = config
        self._gemini_client: genai.Client | None = None
        self._breaker = _ProviderCircuitBreaker(max_failures=2, cooldown_s=300.0)
        self.provider_router = ProviderRouter()
        self.som_grounder = LazySomGrounder()

    def _provider_order(self) -> list[str]:
        pref = (self.config.grounder_provider or "gemini").strip().lower()
        if pref == "nvidia":
            return ["nvidia", "gemini"]
        return ["gemini", "nvidia"]

    async def locate_element(
        self,
        target_description: str,
        jpeg_b64: str | None,
        capture_rect: dict[str, Any],
        *,
        redacted: bool = False,
    ) -> GroundingResult:
        if redacted or not jpeg_b64:
            return GroundingResult(found=False, reason="BLOCKED_PRIVACY_WINDOW", provider="privacy_guard")

        last_err = ""
        for provider in self._provider_order():
            if self._breaker.is_open(provider):
                logger.info("Skipping grounder provider=%s (circuit breaker open)", provider)
                continue

            if provider == "gemini":
                if not self.config.gemini_api_key:
                    continue
                try:
                    res = await self._locate_gemini(target_description, jpeg_b64, capture_rect)
                    self._breaker.record_success("gemini")
                    return res
                except Exception as exc:
                    self._breaker.record_failure("gemini")
                    last_err = str(exc) or type(exc).__name__
                    logger.warning("Gemini grounder failed (%s); trying next provider", last_err)

            elif provider == "nvidia":
                if not self.config.nvidia_api_key:
                    continue
                try:
                    res = await self._locate_nvidia(target_description, jpeg_b64, capture_rect)
                    self._breaker.record_success("nvidia")
                    return res
                except Exception as exc:
                    self._breaker.record_failure("nvidia")
                    last_err = str(exc) or type(exc).__name__
                    logger.warning("NVIDIA grounder failed (%s); trying next provider", last_err)

        return GroundingResult(found=False, reason=last_err or "NO_GROUNDER_AVAILABLE", provider="none")

    async def _locate_nvidia(
        self,
        target_description: str,
        jpeg_b64: str,
        capture_rect: dict[str, Any],
    ) -> GroundingResult:
        prompt = (
            f"Locate the UI element described as: {target_description!r}.\n"
            "Return ONLY strict JSON in 0..1000 normalized screen coordinates:\n"
            '{"found": true, "x": <0..1000>, "y": <0..1000>, "confidence": <0..1>, "label": "<short>"}\n'
            'Or if absent: {"found": false, "reason": "<why>"}'
        )
        payload = {
            "model": self.config.nvidia_grounder_model,
            "temperature": 0.0,
            "max_tokens": 512,
            "stream": False,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{jpeg_b64}"}},
                    ],
                }
            ],
        }
        headers = {
            "Authorization": f"Bearer {self.config.nvidia_api_key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(self.config.nvidia_base_url, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
        elapsed_ms = (time.perf_counter() - t0) * 1000
        content = data["choices"][0]["message"]["content"]
        provider = f"nvidia:{self.config.nvidia_grounder_model}"
        logger.info("Rung 3 grounder provider=%s elapsed_ms=%.0f", provider, elapsed_ms)
        return parse_grounding_payload(content, capture_rect, provider=provider)

    async def _locate_gemini(
        self,
        target_description: str,
        jpeg_b64: str,
        capture_rect: dict[str, Any],
    ) -> GroundingResult:
        if self._gemini_client is None:
            self._gemini_client = genai.Client(api_key=self.config.gemini_api_key)

        prompt = (
            f"Locate the center of the UI element described as: {target_description!r}. "
            "Use normalized 0..1000 coordinates relative to the image width and height."
        )
        image_bytes = base64.b64decode(jpeg_b64)
        t0 = time.perf_counter()
        resp = await self._gemini_client.aio.models.generate_content(
            model=self.config.grounder_fallback_model,
            contents=[
                prompt,
                types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg"),
            ],
            config=types.GenerateContentConfig(
                temperature=0.0,
                max_output_tokens=256,
                response_mime_type="application/json",
                response_schema=_GeminiGroundingSchema,
            ),
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000
        provider = f"gemini:{self.config.grounder_fallback_model}"
        logger.info("Rung 3 grounder provider=%s elapsed_ms=%.0f", provider, elapsed_ms)
        if not resp.text:
            return GroundingResult(found=False, reason="EMPTY_GEMINI_RESPONSE", provider=provider)
        parsed = _GeminiGroundingSchema.model_validate_json(resp.text)
        if not parsed.found:
            return GroundingResult(found=False, reason=parsed.reason or "NOT_FOUND", provider=provider)
        px, py = project_norm_to_physical(parsed.x, parsed.y, capture_rect)
        return GroundingResult(
            found=True,
            x=parsed.x,
            y=parsed.y,
            phys_x=px,
            phys_y=py,
            confidence=parsed.confidence,
            label=parsed.label,
            provider=provider,
        )

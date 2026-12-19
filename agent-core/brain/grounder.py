from __future__ import annotations

import base64
import json
import logging
import re
from typing import Any

import httpx
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from config import Config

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
    """
    Robustly parse:
      - Strict JSON {"found": true, "x": 500, "y": 300, ...}
      - JSON with box/bbox [x1, y1, x2, y2] or point [x, y]
      - Bare [x, y] or [x1, y1, x2, y2] arrays
    Clamps coordinates to [0, 1000] and projects to physical pixels.
    """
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


class VisionGrounder:
    """
    Rung 3 Specialist Pixel Grounder:
      - Primary: NVIDIA Integrate API (qwen/qwen4-35b-a3b) when NVIDIA_API_KEY is configured
      - Fallback: Gemini Vision (gemini-3.8-flash) with strict Pydantic structured output
    """

    def __init__(self, config: Config) -> None:
        self.config = config
        self._gemini_client: genai.Client | None = None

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

        # Try NVIDIA Integrate primary if key is configured.
        if self.config.nvidia_api_key:
            try:
                return await self._locate_nvidia(target_description, jpeg_b64, capture_rect)
            except Exception as exc:
                logger.warning("NVIDIA grounder failed (%s); falling back to %s", exc, self.config.grounder_fallback_model)

        # Fallback to Gemini Vision (works out-of-the-box with only GEMINI_API_KEY).
        if not self.config.gemini_api_key:
            return GroundingResult(found=False, reason="NO_GROUNDER_API_KEY", provider="none")

        return await self._locate_gemini(target_description, jpeg_b64, capture_rect)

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
        async with httpx.AsyncClient(timeout=12.0) as client:
            t0 = __import__("time").perf_counter()
            resp = await client.post(self.config.nvidia_base_url, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
            elapsed_ms = (__import__("time").perf_counter() - t0) * 1000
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
        resp = await self._gemini_client.aio.models.generate_content(
            model=self.config.grounder_fallback_model,
            contents=[
                prompt,
                types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg"),
            ],
            config=types.GenerateContentConfig(
                temperature=0.0,
                response_mime_type="application/json",
                response_schema=_GeminiGroundingSchema,
            ),
        )
        if not resp.text:
            return GroundingResult(found=False, reason="EMPTY_GEMINI_RESPONSE", provider=self.config.grounder_fallback_model)
        parsed = _GeminiGroundingSchema.model_validate_json(resp.text)
        if not parsed.found:
            return GroundingResult(
                found=False,
                reason=parsed.reason or "NOT_FOUND",
                provider=f"gemini:{self.config.grounder_fallback_model}",
            )
        px, py = project_norm_to_physical(parsed.x, parsed.y, capture_rect)
        return GroundingResult(
            found=True,
            x=parsed.x,
            y=parsed.y,
            phys_x=px,
            phys_y=py,
            confidence=parsed.confidence,
            label=parsed.label,
            provider=f"gemini:{self.config.grounder_fallback_model}",
        )

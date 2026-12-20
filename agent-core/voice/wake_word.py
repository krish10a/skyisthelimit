from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Callable

from voice.vad_stt import LocalVoicePipeline, UtteranceResult

# Phonetic near-misses commonly produced by Moonshine Tiny for "Hey Sky"
_DEFAULT_PHONETIC_ALIASES = (
    "hey sky",
    "hey skydive",
    "hey skye",
    "hi sky",
    "ok sky",
    "okay sky",
    "hey skype",
    "haze sky",
    "haze guy",
    "hey s guy",
    "hay sky",
    "a sky",
)


@dataclass(frozen=True)
class WakeMatch:
    phrase: str
    remainder: str
    raw_text: str


def normalize_text(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\s]", " ", (text or "").lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def match_wake_phrase(text: str, configured_phrases: tuple[str, ...] = ()) -> WakeMatch | None:
    """
    Case-insensitive normalized wake-phrase matcher with phonetic near-match tolerance.
    Returns WakeMatch(phrase, remainder, raw_text) if detected, else None.
    Strips the matched wake prefix so inline commands like 'Hey Sky, open WhatsApp'
    yield remainder='open WhatsApp'.
    """
    if not text or not text.strip():
        return None

    # Build ordered list (longest first so "hey skydive" matches before "hey sky").
    pool = set(_DEFAULT_PHONETIC_ALIASES)
    for p in configured_phrases:
        np = normalize_text(p)
        if np:
            pool.add(np)
    ordered = sorted(pool, key=len, reverse=True)

    raw_clean = text.strip()
    norm = normalize_text(raw_clean)
    if not norm:
        return None

    for phrase in ordered:
        # Match at start of utterance (preferred) or anywhere as a whole phrase.
        pat = re.compile(rf"^(?:{re.escape(phrase)})\b[,.\s:\-]*", re.IGNORECASE)
        if re.match(rf"^(?:{re.escape(phrase)})\b", norm):
            # Extract remainder from normalized text to avoid punctuation drift.
            rem = norm[len(phrase) :].strip()
            # Try to preserve original casing if the raw text starts with the wake phrase.
            m_raw = re.match(
                r"^\s*" + r"[\s,.\-]*".join(re.escape(w) for w in phrase.split()) + r"[\s,.\-:!?]*",
                raw_clean,
                re.IGNORECASE,
            )
            if m_raw:
                rem = raw_clean[m_raw.end() :].strip()
            return WakeMatch(phrase=phrase, remainder=rem, raw_text=raw_clean)

    # Secondary check: wake phrase appearing right after a short filler word ("um hey sky ...")
    for phrase in ordered:
        idx = norm.find(phrase)
        if 0 < idx <= 12:
            after = norm[idx + len(phrase) :].strip()
            if idx == 0 or norm[idx - 1] == " ":
                return WakeMatch(phrase=phrase, remainder=after, raw_text=raw_clean)

    return None


class WakeWordEngine:
    """
    Local CPU wake-word standby wrapper around LocalVoicePipeline (Silero VAD + sherpa-onnx).
    0 API calls, 0 VRAM. Never forwards ambient non-wake speech to Gemini.
    """

    def __init__(
        self,
        voice_pipeline: LocalVoicePipeline,
        phrases: tuple[str, ...] = (),
        on_wake: Callable[[WakeMatch, float], None] | None = None,
    ) -> None:
        self.voice_pipeline = voice_pipeline
        self.phrases = phrases
        self.on_wake = on_wake
        self._orig_on_utterance = voice_pipeline.on_utterance
        self._enabled = False

    @property
    def is_listening(self) -> bool:
        return self._enabled and self.voice_pipeline.is_listening

    def start(self) -> None:
        if self._enabled:
            return
        self._enabled = True
        self.voice_pipeline.on_utterance = self._handle_utterance
        if not self.voice_pipeline.is_ready:
            self.voice_pipeline.load_models()
        self.voice_pipeline.start_mic()

    def stop(self) -> None:
        if not self._enabled:
            return
        self._enabled = False
        self.voice_pipeline.stop_mic()
        self.voice_pipeline.on_utterance = self._orig_on_utterance

    def process_text_for_test(self, text: str, decode_ms: float = 0.0) -> WakeMatch | None:
        match = match_wake_phrase(text, self.phrases)
        if match and self.on_wake:
            self.on_wake(match, decode_ms)
        return match

    def _handle_utterance(self, utt: UtteranceResult) -> None:
        if not self._enabled:
            return
        match = match_wake_phrase(utt.text, self.phrases)
        if match and self.on_wake:
            self.on_wake(match, utt.decode_ms)

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
WINDOW_SIZE = 512


@dataclass(frozen=True)
class UtteranceResult:
    text: str
    decode_ms: float
    duration_s: float
    used_speculative: bool = False


def compute_rms(samples: np.ndarray) -> float:
    if samples.size == 0:
        return 0.0
    val = float(np.sqrt(np.mean(np.square(samples, dtype=np.float32))))
    return max(0.0, min(1.0, val * 3.5))


class LocalVoicePipeline:
    """
    Gear 0 CPU-only voice pipeline (Silero VAD + sherpa-onnx Moonshine Tiny / Parakeet INT8).
    RTX 2050 VRAM stays untouched (provider='cpu', num_threads=4).
    Supports both live sounddevice mic capture AND deterministic feed_pcm() testing.
    """

    def __init__(
        self,
        *,
        models_dir: Path | None = None,
        preset: str = "moonshine_tiny",
        num_threads: int = 4,
        on_level: Callable[[float, str | None], None] | None = None,
        on_utterance: Callable[[UtteranceResult], None] | None = None,
        on_pcm_frame: Callable[[np.ndarray, int], None] | None = None,
    ) -> None:
        self.models_dir = models_dir or (
            Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "WinSkydive" / "models"
        )
        self.preset = preset
        self.num_threads = num_threads
        self.on_level = on_level
        self.on_utterance = on_utterance
        self.on_pcm_frame = on_pcm_frame

        self._vad = None
        self._recognizer = None
        self._ready = False
        self._stream = None
        self._listening = False
        self._decode_lock = threading.Lock()
        self._last_level_ts = 0.0

        # Speculative pre-decode state
        self._buffer: list[np.ndarray] = []
        self._in_speech = False
        self._silence_samples = 0
        self._spec_done = False
        self._spec_text = ""
        self._spec_ts = 0.0
        self._spec_decode_ms = 0.0

    @property
    def is_ready(self) -> bool:
        return self._ready

    @property
    def is_listening(self) -> bool:
        return self._listening

    def load_models(self) -> None:
        if self._ready:
            return
        import sherpa_onnx

        vad_path = self.models_dir / "silero_vad.onnx"
        if not vad_path.exists():
            raise FileNotFoundError(f"Silero VAD model missing: {vad_path}. Run scripts/download_voice_models.py")

        vad_cfg = sherpa_onnx.VadModelConfig()
        vad_cfg.silero_vad.model = str(vad_path)
        vad_cfg.silero_vad.threshold = 0.45
        vad_cfg.silero_vad.min_silence_duration = 0.45
        vad_cfg.silero_vad.min_speech_duration = 0.20
        vad_cfg.silero_vad.max_speech_duration = 15.0
        vad_cfg.sample_rate = SAMPLE_RATE
        vad_cfg.num_threads = 1
        vad_cfg.provider = "cpu"
        self._vad = sherpa_onnx.VoiceActivityDetector(vad_cfg, buffer_size_in_seconds=20)

        if self.preset == "parakeet":
            model_dir = self.models_dir / "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8"
            self._recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
                encoder=str(model_dir / "encoder.int8.onnx"),
                decoder=str(model_dir / "decoder.int8.onnx"),
                joiner=str(model_dir / "joiner.int8.onnx"),
                tokens=str(model_dir / "tokens.txt"),
                num_threads=self.num_threads,
                provider="cpu",
                model_type="nemo_transducer",
            )
        else:
            model_dir = self.models_dir / "sherpa-onnx-moonshine-tiny-en-int8"
            if not model_dir.exists():
                raise FileNotFoundError(f"Moonshine model missing: {model_dir}. Run scripts/download_voice_models.py")
            self._recognizer = sherpa_onnx.OfflineRecognizer.from_moonshine(
                preprocessor=str(model_dir / "preprocess.onnx"),
                encoder=str(model_dir / "encode.int8.onnx"),
                uncached_decoder=str(model_dir / "uncached_decode.int8.onnx"),
                cached_decoder=str(model_dir / "cached_decode.int8.onnx"),
                tokens=str(model_dir / "tokens.txt"),
                num_threads=self.num_threads,
                provider="cpu",
            )

        self._ready = True
        logger.info("LocalVoicePipeline ready (preset=%s, provider=cpu, threads=%d)", self.preset, self.num_threads)

    def decode_samples(self, samples: np.ndarray) -> tuple[str, float]:
        if not self._ready or self._recognizer is None:
            raise RuntimeError("LocalVoicePipeline models not loaded.")
        audio = np.asarray(samples, dtype=np.float32).reshape(-1)
        if audio.size < 1600:
            return "", 0.0
        t0 = time.perf_counter()
        with self._decode_lock:
            stream = self._recognizer.create_stream()
            stream.accept_waveform(SAMPLE_RATE, audio)
            self._recognizer.decode_stream(stream)
            text = (stream.result.text or "").strip()
        decode_ms = (time.perf_counter() - t0) * 1000.0
        return text, decode_ms

    def _reset_utterance_state(self) -> None:
        self._buffer.clear()
        self._in_speech = False
        self._silence_samples = 0
        self._spec_done = False
        self._spec_text = ""
        self._spec_ts = 0.0
        self._spec_decode_ms = 0.0

    def _emit_level(self, rms: float, partial: str | None = None, force: bool = False) -> None:
        if not self.on_level:
            return
        now = time.monotonic()
        if force or (now - self._last_level_ts) >= (1.0 / 18.0):
            self._last_level_ts = now
            try:
                self.on_level(rms, partial)
            except Exception:
                pass

    def feed_pcm(self, samples: np.ndarray) -> list[UtteranceResult]:
        """
        Feed 16 kHz mono float32 PCM samples synchronously (used by mic callback & deterministic tests).
        Returns any completed UtteranceResult objects produced during this chunk.
        """
        if not self._ready or self._vad is None:
            self.load_models()
        assert self._vad is not None

        audio = np.asarray(samples, dtype=np.float32).reshape(-1)
        if audio.size == 0:
            return []

        if self.on_pcm_frame is not None:
            try:
                self.on_pcm_frame(audio, SAMPLE_RATE)
            except Exception:
                pass

        rms = compute_rms(audio)
        self._emit_level(rms, self._spec_text if self._spec_text else None)

        results: list[UtteranceResult] = []
        self._vad.accept_waveform(audio)

        # Drain completed VAD speech segments (copy samples BEFORE pop!).
        while not self._vad.empty():
            seg = self._vad.front
            seg_samples = np.array(seg.samples, dtype=np.float32, copy=True)
            self._vad.pop()
            duration_s = seg_samples.size / float(SAMPLE_RATE)

            # Reuse speculative transcript if it completed within 250 ms.
            if self._spec_text and (time.monotonic() - self._spec_ts) <= 0.25:
                results.append(
                    UtteranceResult(
                        text=self._spec_text,
                        decode_ms=round(self._spec_decode_ms, 1),
                        duration_s=round(duration_s, 2),
                        used_speculative=True,
                    )
                )
            else:
                text, decode_ms = self.decode_samples(seg_samples)
                if text:
                    results.append(
                        UtteranceResult(
                            text=text,
                            decode_ms=round(decode_ms, 1),
                            duration_s=round(duration_s, 2),
                            used_speculative=False,
                        )
                    )
            self._reset_utterance_state()

        # Track micro-pause for ONE speculative preview decode (>= 0.5 s audio + 150 ms quiet).
        if self._vad.is_speech_detected():
            self._in_speech = True
            self._buffer.append(audio.copy())
            self._silence_samples = 0
        elif self._in_speech:
            self._buffer.append(audio.copy())
            self._silence_samples += audio.size
            total_samples = sum(c.size for c in self._buffer)
            if (
                not self._spec_done
                and total_samples >= int(0.5 * SAMPLE_RATE)
                and self._silence_samples >= int(0.15 * SAMPLE_RATE)
            ):
                self._spec_done = True
                merged = np.concatenate(self._buffer)
                text, decode_ms = self.decode_samples(merged)
                if text:
                    self._spec_text = text
                    self._spec_ts = time.monotonic()
                    self._spec_decode_ms = decode_ms
                    self._emit_level(rms, text, force=True)

        if self.on_utterance:
            for r in results:
                self.on_utterance(r)

        return results

    def flush(self) -> list[UtteranceResult]:
        if self._vad is None:
            return []
        self._vad.flush()
        results: list[UtteranceResult] = []
        while not self._vad.empty():
            seg = self._vad.front
            seg_samples = np.array(seg.samples, dtype=np.float32, copy=True)
            self._vad.pop()
            text, decode_ms = self.decode_samples(seg_samples)
            if text:
                results.append(
                    UtteranceResult(
                        text=text,
                        decode_ms=round(decode_ms, 1),
                        duration_s=round(seg_samples.size / float(SAMPLE_RATE), 2),
                    )
                )
        self._reset_utterance_state()
        if self.on_utterance:
            for r in results:
                self.on_utterance(r)
        return results

    def start_mic(self) -> None:
        if self._listening:
            return
        if not self._ready:
            self.load_models()
        import sounddevice as sd

        def _callback(indata, frames, time_info, status) -> None:
            if not self._listening:
                return
            mono = np.asarray(indata[:, 0], dtype=np.float32).copy()
            self.feed_pcm(mono)

        self._reset_utterance_state()
        self._listening = True
        self._stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="float32",
            blocksize=WINDOW_SIZE,
            callback=_callback,
        )
        self._stream.start()
        logger.info("Local mic listening started (16 kHz mono)")

    def stop_mic(self) -> None:
        self._listening = False
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        logger.info("Local mic listening stopped")

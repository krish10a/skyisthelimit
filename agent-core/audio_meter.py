from __future__ import annotations

import math
import threading
import time
from typing import Any

import numpy as np

_NUM_BANDS = 8
_LOW_FORMANT_HZ = 80.0
_HIGH_FORMANT_HZ = 4000.0
_LOG1P_K = 8.0
_LOG1P_DENOM = math.log1p(_LOG1P_K)
_INT16_SCALE = np.float32(1.0 / 32768.0)
_AGC_MAX_CEILING = 2.0


def _compress_perceptual(val: float) -> float:
    """Map normalized [0, 1] amplitude into perceptual [0, 1] via power/log curve."""
    if val <= 0.0:
        return 0.0
    if val >= 1.0:
        return 1.0
    return min(1.0, max(0.0, 0.5 * (val ** 0.45) + 0.5 * (math.log1p(_LOG1P_K * val) / _LOG1P_DENOM)))


class AudioMeter:
    """
    CPU-only, numpy-only audio level + 8-band voice-formant meter (< 0.3 ms per 20-40 ms frame).
    Thread-safe via threading.Lock; never mutates caller PCM buffers; never logs PCM or frames.
    """

    def __init__(
        self,
        *,
        min_interval_ms: float = 28.0,
        noise_floor: float = 0.006,
        active_threshold: float = 0.025,
        attack_alpha: float = 0.55,
        release_alpha: float = 0.25,
        agc_decay: float = 0.992,
        agc_min_ceiling: float = 0.18,
    ) -> None:
        self.min_interval_ms = float(min_interval_ms)
        self.noise_floor = float(noise_floor)
        self.active_threshold = float(active_threshold)
        self.attack_alpha = float(attack_alpha)
        self.release_alpha = float(release_alpha)
        self.agc_decay = float(agc_decay)
        self.agc_min_ceiling = float(agc_min_ceiling)

        self._lock = threading.Lock()
        self._fft_cache: dict[tuple[int, int], tuple[np.ndarray, list[np.ndarray], float]] = {}

        self._ceiling: float = self.agc_min_ceiling
        self._smooth_level: float = 0.0
        self._smooth_peak: float = 0.0
        self._smooth_bands: list[float] = [0.0] * _NUM_BANDS
        self._was_active: bool = False
        self._last_emit_ms: float | None = None

    def reset(self) -> None:
        with self._lock:
            self._ceiling = self.agc_min_ceiling
            self._smooth_level = 0.0
            self._smooth_peak = 0.0
            self._smooth_bands = [0.0] * _NUM_BANDS
            self._was_active = False
            self._last_emit_ms = None

    def _decode_pcm(
        self,
        pcm: bytes | bytearray | memoryview | np.ndarray,
        pcm_dtype: str,
    ) -> np.ndarray | None:
        if isinstance(pcm, np.ndarray):
            if pcm.size == 0:
                return None
            flat = pcm.reshape(-1)
            if flat.dtype == np.int16 or (pcm_dtype == "int16" and np.issubdtype(flat.dtype, np.integer)):
                x = flat.astype(np.float32, copy=True) * _INT16_SCALE
            elif np.issubdtype(flat.dtype, np.integer):
                info = np.iinfo(flat.dtype)
                scale = np.float32(1.0 / max(abs(info.min), info.max))
                x = flat.astype(np.float32, copy=True) * scale
            else:
                x = np.array(flat, dtype=np.float32, copy=True)
        elif isinstance(pcm, (bytes, bytearray, memoryview)):
            if pcm_dtype == "int16":
                elem_size = 2
                np_dtype = np.int16
            elif pcm_dtype == "float32":
                elem_size = 4
                np_dtype = np.float32
            else:
                raise ValueError(f"Unsupported pcm_dtype: {pcm_dtype!r}")

            mv = memoryview(pcm)
            if mv.format != "B":
                mv = mv.cast("B")
            usable = mv.nbytes - (mv.nbytes % elem_size)
            if usable < elem_size:
                return None
            arr = np.frombuffer(mv[:usable], dtype=np_dtype)
            if pcm_dtype == "int16":
                x = arr.astype(np.float32) * _INT16_SCALE
            else:
                x = np.array(arr, dtype=np.float32, copy=True)
        else:
            raise TypeError(f"Unsupported pcm type: {type(pcm).__name__}")

        if x.size == 0:
            return None
        if not bool(np.isfinite(x).all()):
            x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
        np.clip(x, -4.0, 4.0, out=x)
        return x

    def _get_fft_plan(self, n: int, sample_rate: int) -> tuple[np.ndarray, list[np.ndarray], float]:
        sr = max(1, int(sample_rate))
        key = (n, sr)
        cached = self._fft_cache.get(key)
        if cached is not None:
            return cached

        window = np.hanning(n).astype(np.float32) if n >= 2 else np.ones(n, dtype=np.float32)
        win_sum = float(np.sum(window))
        win_scale = (2.0 / win_sum) if win_sum > 1e-9 else 1.0

        nyquist_safe = sr * 0.48
        hi_hz = min(_HIGH_FORMANT_HZ, nyquist_safe)
        lo_hz = min(_LOW_FORMANT_HZ, max(1.0, hi_hz * 0.2))
        if hi_hz <= lo_hz:
            hi_hz = max(lo_hz + 1.0, nyquist_safe)

        edges = np.geomspace(lo_hz, hi_hz, _NUM_BANDS + 1)
        freqs = np.fft.rfftfreq(n, d=1.0 / float(sr))

        band_bins: list[np.ndarray] = []
        for i in range(_NUM_BANDS):
            f_lo = float(edges[i])
            f_hi = float(edges[i + 1])
            if i < _NUM_BANDS - 1:
                idx = np.where((freqs >= f_lo) & (freqs < f_hi))[0]
            else:
                idx = np.where((freqs >= f_lo) & (freqs <= f_hi))[0]
            if idx.size == 0:
                center = 0.5 * (f_lo + f_hi)
                nearest = int(np.argmin(np.abs(freqs - center)))
                idx = np.array([nearest], dtype=np.intp)
            band_bins.append(idx)

        plan = (window, band_bins, win_scale)
        # Keep cache bounded in case arbitrary test frame lengths are passed.
        if len(self._fft_cache) >= 64:
            self._fft_cache.clear()
        self._fft_cache[key] = plan
        return plan

    def _resolve_times(self, now_ms: float | None) -> tuple[float, int]:
        if now_ms is None:
            return time.monotonic() * 1000.0, int(time.time() * 1000)
        ts = float(now_ms)
        return ts, int(round(ts))

    def process(
        self,
        pcm: bytes | bytearray | memoryview | np.ndarray,
        *,
        sample_rate: int = 16000,
        source: str = "mic",
        pcm_dtype: str = "int16",
        now_ms: float | None = None,
    ) -> dict[str, Any] | None:
        x = self._decode_pcm(pcm, pcm_dtype)
        if x is None:
            return None

        raw_rms = float(np.sqrt(np.mean(x * x, dtype=np.float32)))
        raw_peak = float(np.max(np.abs(x)))

        with self._lock:
            clock_ms, ts_ms = self._resolve_times(now_ms)

            # Update slow-decaying AGC ceiling (capped to avoid pathological spikes poisoning AGC)
            self._ceiling = min(
                _AGC_MAX_CEILING,
                max(self.agc_min_ceiling, max(raw_peak, self._ceiling * self.agc_decay)),
            )
            inv_ceiling = 1.0 / self._ceiling

            adj_rms = max(0.0, raw_rms - self.noise_floor)
            adj_peak = max(0.0, raw_peak - self.noise_floor)

            target_level = _compress_perceptual(adj_rms * inv_ceiling)
            target_peak = _compress_perceptual(adj_peak * inv_ceiling)

            # 8 log-spaced voice-formant FFT bands (80 Hz - 4000 Hz)
            window, band_bins, win_scale = self._get_fft_plan(x.size, sample_rate)
            spec = np.abs(np.fft.rfft(x * window)) * win_scale

            band_floor = self.noise_floor * 0.5
            target_bands: list[float] = []
            for idx in band_bins:
                slice_mag = spec[idx]
                peak_bin = float(np.max(slice_mag))
                rms_bin = float(np.sqrt(np.mean(slice_mag * slice_mag)))
                band_amp = 0.65 * peak_bin + 0.35 * rms_bin
                adj_band = max(0.0, band_amp - band_floor)
                target_bands.append(_compress_perceptual(adj_band * inv_ceiling))

            # Asymmetric attack / release EMA smoothing
            alpha_lvl = self.attack_alpha if target_level >= self._smooth_level else self.release_alpha
            self._smooth_level += alpha_lvl * (target_level - self._smooth_level)

            alpha_pk = self.attack_alpha if target_peak >= self._smooth_peak else self.release_alpha
            self._smooth_peak += alpha_pk * (target_peak - self._smooth_peak)

            for i in range(_NUM_BANDS):
                tb = target_bands[i]
                sb = self._smooth_bands[i]
                alpha_b = self.attack_alpha if tb >= sb else self.release_alpha
                self._smooth_bands[i] = sb + alpha_b * (tb - sb)

            # Silence gating
            is_silent = (raw_rms < self.noise_floor) or (self._smooth_level < self.active_threshold)
            if is_silent:
                self._smooth_level = 0.0
                self._smooth_peak = 0.0
                self._smooth_bands = [0.0] * _NUM_BANDS
                if not self._was_active:
                    return None
                self._was_active = False
                self._last_emit_ms = clock_ms
                return {
                    "type": "ui.audio_level",
                    "source": source,
                    "level": 0.0,
                    "peak": 0.0,
                    "bands": [0.0] * _NUM_BANDS,
                    "speaking": False,
                    "ts_ms": ts_ms,
                }

            # Rate limiting for active frames
            if self._last_emit_ms is not None and (clock_ms - self._last_emit_ms) < self.min_interval_ms:
                return None

            self._last_emit_ms = clock_ms
            self._was_active = True

            level_out = round(min(1.0, max(0.0, self._smooth_level)), 3)
            peak_out = round(min(1.0, max(0.0, self._smooth_peak)), 3)
            bands_out = [round(min(1.0, max(0.0, b)), 3) for b in self._smooth_bands]

            return {
                "type": "ui.audio_level",
                "source": source,
                "level": level_out,
                "peak": peak_out,
                "bands": bands_out,
                "speaking": True,
                "ts_ms": ts_ms,
            }

    def flush_idle(
        self,
        *,
        source: str = "idle",
        now_ms: float | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            self._smooth_level = 0.0
            self._smooth_peak = 0.0
            self._smooth_bands = [0.0] * _NUM_BANDS
            if not self._was_active:
                return None
            clock_ms, ts_ms = self._resolve_times(now_ms)
            self._was_active = False
            self._last_emit_ms = clock_ms
            return {
                "type": "ui.audio_level",
                "source": source,
                "level": 0.0,
                "peak": 0.0,
                "bands": [0.0] * _NUM_BANDS,
                "speaking": False,
                "ts_ms": ts_ms,
            }

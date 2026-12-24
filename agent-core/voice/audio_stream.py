from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Callable

import numpy as np

logger = logging.getLogger(__name__)

MIC_RATE = 16000
MIC_CHUNK_SAMPLES = 320  # 20 ms @ 16 kHz (low-latency full-duplex)
PLAYBACK_RATE = 24000
PLAYBACK_BLOCK_SAMPLES = 480  # 20 ms @ 24 kHz


class SpeechDsp:
    """
    Pure-numpy speech cleanup (< 0.5 ms CPU per 20 ms frame):
      - First-order 80 Hz high-pass filter (strips laptop fan hum & DC offset)
      - Soft AGC targeting RMS ~0.12 (max gain 4.0x) with soft limiter (tanh)
      - Clean linear resampling from native device rate (e.g., 44100/48000 Hz) -> 16000 Hz
    """

    def __init__(self, target_rms: float = 0.12, max_gain: float = 4.0) -> None:
        self.target_rms = target_rms
        self.max_gain = max_gain
        self._hp_prev_x = 0.0
        self._hp_prev_y = 0.0
        self._gain = 1.0
        # High-pass coeff for 80 Hz @ 16 kHz: RC / (RC + dt) ~ 0.9695
        self._hp_alpha = 0.9695

    def resample_to_16k(self, samples: np.ndarray, src_rate: int) -> np.ndarray:
        if src_rate == MIC_RATE or samples.size == 0:
            return samples
        out_len = max(1, int(round(samples.size * (MIC_RATE / float(src_rate)))))
        x_old = np.linspace(0.0, 1.0, num=samples.size, endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=out_len, endpoint=False)
        return np.interp(x_new, x_old, samples).astype(np.float32)

    def process_float32(self, samples: np.ndarray) -> np.ndarray:
        if samples.size == 0:
            return samples

        x = np.asarray(samples, dtype=np.float32)

        # First-order high-pass filter (80 Hz @ 16 kHz)
        y = np.empty_like(x)
        prev_x = self._hp_prev_x
        prev_y = self._hp_prev_y
        alpha = self._hp_alpha
        for i in range(x.size):
            xi = float(x[i])
            yi = alpha * (prev_y + xi - prev_x)
            y[i] = yi
            prev_x = xi
            prev_y = yi
        self._hp_prev_x = prev_x
        self._hp_prev_y = prev_y

        # Smooth soft AGC (only boost above tiny noise floor so hiss isn't amplified)
        rms = float(np.sqrt(np.mean(np.square(y, dtype=np.float32))))
        if rms > 0.008:
            desired = min(self.max_gain, max(0.5, self.target_rms / rms))
            self._gain = 0.85 * self._gain + 0.15 * desired
        else:
            self._gain = 0.95 * self._gain + 0.05 * 1.0

        boosted = y * self._gain
        # Soft limiter keeps peaks cleanly in [-1, 1] without hard clipping
        return np.tanh(boosted).astype(np.float32)


class AudioStreamManager:
    """
    v2.0.0 Full-Duplex Audio Manager:
      - Auto-detects Windows input device native sample rate (16 kHz preferred, resamples 44.1/48 kHz cleanly)
      - Pure-numpy 80 Hz high-pass + soft AGC speech DSP
      - Low-latency 24 kHz playback ring buffer (20 ms blocks) with < 5 ms flush_playback() barge-in
      - Non-breaking echo gate: NEVER emits zero-filled silence frames!
        Returns None while gated (caller pauses uplink without feeding dead bytes).
    """

    BARGE_IN_RMS_THRESHOLD = 0.16
    BARGE_IN_CONSECUTIVE_FRAMES = 3
    ECHO_TAIL_S = 0.18

    def __init__(
        self,
        *,
        echo_gate: bool = True,
        dsp_enabled: bool = True,
        on_mic_pcm: Callable[[bytes, int], None] | None = None,
        on_playback_pcm: Callable[[bytes | None, int], None] | None = None,
    ) -> None:
        self.echo_gate = echo_gate
        self.dsp_enabled = dsp_enabled
        self.on_mic_pcm = on_mic_pcm
        self.on_playback_pcm = on_playback_pcm
        self.dsp = SpeechDsp()

        self._buf_lock = threading.Lock()
        self._playback_cb_lock = threading.Lock()
        self._playback_buf = bytearray()
        self._last_playback_end_ts = 0.0
        self._was_playing_block = False
        self._playback_epoch = 0
        self._barge_in_hits = 0

        self._mic_stream = None
        self._spk_stream = None
        self._running = False
        self._muted = False
        self._input_rate = MIC_RATE
        self._loop: asyncio.AbstractEventLoop | None = None
        self.uplink_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=128)

    @property
    def is_muted(self) -> bool:
        return self._muted

    def set_muted(self, muted: bool) -> None:
        self._muted = muted

    @property
    def is_playing_audio(self) -> bool:
        with self._buf_lock:
            if len(self._playback_buf) > 0:
                return True
        return (time.monotonic() - self._last_playback_end_ts) < self.ECHO_TAIL_S

    @property
    def buffered_bytes(self) -> int:
        with self._buf_lock:
            return len(self._playback_buf)

    def enqueue_playback(self, pcm_24k_int16: bytes) -> None:
        if not pcm_24k_int16:
            return
        with self._buf_lock:
            self._playback_buf.extend(pcm_24k_int16)
            self._last_playback_end_ts = time.monotonic()

    def flush_playback(self) -> float:
        """Clear pending playback buffer immediately for barge-in (< 5 ms)."""
        t0 = time.perf_counter()
        with self._buf_lock:
            was_active = self._was_playing_block or len(self._playback_buf) > 0
            self._playback_buf.clear()
            self._last_playback_end_ts = 0.0
            self._was_playing_block = False
            self._playback_epoch += 1
        self._barge_in_hits = 0
        if was_active and self.on_playback_pcm is not None:
            with self._playback_cb_lock:
                try:
                    self.on_playback_pcm(None, PLAYBACK_RATE)
                except Exception:
                    pass
        return (time.perf_counter() - t0) * 1000.0

    def process_mic_chunk(self, pcm_16k_int16: bytes) -> bytes:
        """
        Backward-compatible v1.x echo gate method (returns silence when gated).
        For v2.0.0 non-breaking Hybrid VAD uplink (returns None when gated), use filter_mic_chunk().
        """
        out = self.filter_mic_chunk(pcm_16k_int16)
        if out is None:
            return bytes(len(pcm_16k_int16))
        return out

    def filter_mic_chunk(self, pcm_16k_int16: bytes) -> bytes | None:
        """
        Non-breaking v2.0.0 echo gate:
          - Returns None when muted or echo-gated (caller sends ZERO dead bytes).
          - Flushes playback on sustained barge-in (RMS > 0.16 for 3 consecutive frames).
        """
        if not pcm_16k_int16 or self._muted:
            return None
        if not self.echo_gate or not self.is_playing_audio:
            self._barge_in_hits = 0
            return pcm_16k_int16

        arr = np.frombuffer(pcm_16k_int16, dtype=np.int16).astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(np.square(arr)))) if arr.size > 0 else 0.0
        if rms >= self.BARGE_IN_RMS_THRESHOLD:
            self._barge_in_hits += 1
            if self._barge_in_hits >= self.BARGE_IN_CONSECUTIVE_FRAMES:
                self.flush_playback()
                return pcm_16k_int16
            return None
        self._barge_in_hits = 0
        return None

    def _choose_input_rate(self) -> int:
        try:
            import sounddevice as sd
            sd.check_input_settings(samplerate=MIC_RATE, channels=1, dtype="float32")
            return MIC_RATE
        except Exception:
            try:
                import sounddevice as sd
                dev = sd.query_devices(kind="input")
                return int(dev.get("default_samplerate", 48000))
            except Exception:
                return MIC_RATE

    def start(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        if self._running:
            return
        import sounddevice as sd

        self._loop = loop or asyncio.get_running_loop()
        self._input_rate = self._choose_input_rate()
        in_block = max(1, int(round(MIC_CHUNK_SAMPLES * (self._input_rate / float(MIC_RATE)))))
        self._running = True

        def _mic_cb(indata, frames, time_info, status) -> None:
            if not self._running:
                return
            mono = np.asarray(indata[:, 0], dtype=np.float32)
            if self._input_rate != MIC_RATE:
                mono = self.dsp.resample_to_16k(mono, self._input_rate)
            if self.dsp_enabled:
                mono = self.dsp.process_float32(mono)
            pcm = (np.clip(mono, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
            filtered = self.filter_mic_chunk(pcm)
            if filtered is not None:
                if self.on_mic_pcm is not None and not (self.echo_gate and self.is_playing_audio):
                    try:
                        self.on_mic_pcm(filtered, MIC_RATE)
                    except Exception:
                        pass
                if self._loop is not None:
                    def _push() -> None:
                        if not self.uplink_queue.full():
                            self.uplink_queue.put_nowait(filtered)
                    try:
                        self._loop.call_soon_threadsafe(_push)
                    except RuntimeError:
                        pass

        def _spk_cb(outdata, frames, time_info, status) -> None:
            needed = frames * 2
            played_chunk: bytes | None = None
            drained = False
            with self._buf_lock:
                epoch = self._playback_epoch
                if len(self._playback_buf) >= needed:
                    chunk = bytes(self._playback_buf[:needed])
                    del self._playback_buf[:needed]
                    self._last_playback_end_ts = time.monotonic()
                    self._was_playing_block = True
                    played_chunk = chunk
                elif len(self._playback_buf) > 0:
                    avail = len(self._playback_buf)
                    real_chunk = bytes(self._playback_buf)
                    chunk = real_chunk + bytes(needed - avail)
                    self._playback_buf.clear()
                    self._last_playback_end_ts = time.monotonic()
                    self._was_playing_block = True
                    played_chunk = real_chunk
                else:
                    chunk = bytes(needed)
                    if self._was_playing_block:
                        self._was_playing_block = False
                        drained = True
            outdata[:] = np.frombuffer(chunk, dtype=np.int16).reshape(-1, 1)
            if self.on_playback_pcm is not None and (played_chunk is not None or drained):
                with self._playback_cb_lock:
                    try:
                        if played_chunk is not None:
                            if epoch == self._playback_epoch:
                                self.on_playback_pcm(played_chunk, PLAYBACK_RATE)
                        elif drained:
                            self.on_playback_pcm(None, PLAYBACK_RATE)
                    except Exception:
                        pass

        self._spk_stream = sd.OutputStream(
            samplerate=PLAYBACK_RATE,
            channels=1,
            dtype="int16",
            blocksize=PLAYBACK_BLOCK_SAMPLES,
            callback=_spk_cb,
        )
        self._mic_stream = sd.InputStream(
            samplerate=self._input_rate,
            channels=1,
            dtype="float32",
            blocksize=in_block,
            callback=_mic_cb,
        )
        self._spk_stream.start()
        self._mic_stream.start()
        logger.info("AudioStreamManager started (in=%dHz->16kHz / out=24kHz, echo_gate=%s)", self._input_rate, self.echo_gate)

    def stop(self) -> None:
        self._running = False
        for stream in (self._mic_stream, self._spk_stream):
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass
        self._mic_stream = None
        self._spk_stream = None
        self.flush_playback()
        logger.info("AudioStreamManager stopped")

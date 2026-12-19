from __future__ import annotations

import asyncio
import logging
import threading
import time

import numpy as np

logger = logging.getLogger(__name__)

MIC_RATE = 16000
MIC_CHUNK_SAMPLES = 640  # 40 ms @ 16 kHz
PLAYBACK_RATE = 24000


class AudioStreamManager:
    """
    Gear 1 bidirectional audio manager:
      - Mic uplink: 16 kHz mono int16 PCM (40 ms chunks) -> asyncio.Queue
      - Speaker playback: 24 kHz mono int16 PCM thread-safe ring buffer
      - Instant barge-in: flush_playback() clears buffer in < 5 ms
      - Laptop Echo Gate: suppresses mic uplink while speaker plays + 220 ms tail,
        unless mic RMS exceeds high barge-in threshold (0.18).
    """

    BARGE_IN_RMS_THRESHOLD = 0.18
    ECHO_TAIL_S = 0.22

    def __init__(self, *, echo_gate: bool = True) -> None:
        self.echo_gate = echo_gate
        self._buf_lock = threading.Lock()
        self._playback_buf = bytearray()
        self._last_playback_end_ts = 0.0

        self._mic_stream = None
        self._spk_stream = None
        self._running = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self.uplink_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=64)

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
        """Clear pending playback buffer immediately for barge-in (<5 ms)."""
        t0 = time.perf_counter()
        with self._buf_lock:
            self._playback_buf.clear()
            self._last_playback_end_ts = 0.0
        return (time.perf_counter() - t0) * 1000.0

    def process_mic_chunk(self, pcm_16k_int16: bytes) -> bytes:
        """Apply optional laptop echo gate to a raw 16 kHz int16 PCM chunk."""
        if not pcm_16k_int16:
            return b""
        if not self.echo_gate or not self.is_playing_audio:
            return pcm_16k_int16

        arr = np.frombuffer(pcm_16k_int16, dtype=np.int16).astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(np.square(arr)))) if arr.size > 0 else 0.0
        if rms >= self.BARGE_IN_RMS_THRESHOLD:
            return pcm_16k_int16
        # Suppress speaker echo with silence frame of identical length.
        return bytes(len(pcm_16k_int16))

    def start(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        if self._running:
            return
        import sounddevice as sd

        self._loop = loop or asyncio.get_running_loop()
        self._running = True

        def _mic_cb(indata, frames, time_info, status) -> None:
            if not self._running:
                return
            raw = bytes(indata)
            gated = self.process_mic_chunk(raw)
            if self._loop is not None:
                def _push() -> None:
                    if not self.uplink_queue.full():
                        self.uplink_queue.put_nowait(gated)
                self._loop.call_soon_threadsafe(_push)

        def _spk_cb(outdata, frames, time_info, status) -> None:
            needed = frames * 2  # int16 mono
            with self._buf_lock:
                if len(self._playback_buf) >= needed:
                    chunk = bytes(self._playback_buf[:needed])
                    del self._playback_buf[:needed]
                    self._last_playback_end_ts = time.monotonic()
                elif len(self._playback_buf) > 0:
                    avail = len(self._playback_buf)
                    chunk = bytes(self._playback_buf) + bytes(needed - avail)
                    self._playback_buf.clear()
                    self._last_playback_end_ts = time.monotonic()
                else:
                    chunk = bytes(needed)
            outdata[:] = np.frombuffer(chunk, dtype=np.int16).reshape(-1, 1)

        self._spk_stream = sd.OutputStream(
            samplerate=PLAYBACK_RATE,
            channels=1,
            dtype="int16",
            callback=_spk_cb,
        )
        self._mic_stream = sd.InputStream(
            samplerate=MIC_RATE,
            channels=1,
            dtype="int16",
            blocksize=MIC_CHUNK_SAMPLES,
            callback=_mic_cb,
        )
        self._spk_stream.start()
        self._mic_stream.start()
        logger.info("AudioStreamManager started (16kHz in / 24kHz out, echo_gate=%s)", self.echo_gate)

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

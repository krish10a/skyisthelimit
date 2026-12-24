from __future__ import annotations

import asyncio
import json
import logging
import sys
import threading
import time
import types
import warnings
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import websockets

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

import telemetry  # noqa: E402
from audio_meter import AudioMeter  # noqa: E402
from ipc.windriver_client import WinDriverClient  # noqa: E402


def _make_tone(
    freq_hz: float,
    sample_rate: int,
    *,
    duration_s: float = 0.03,
    amplitude: float = 0.25,
    dtype: str = "int16",
) -> np.ndarray:
    n = int(round(sample_rate * duration_s))
    t = np.arange(n, dtype=np.float64) / float(sample_rate)
    wave = amplitude * np.sin(2.0 * np.pi * freq_hz * t)
    if dtype == "int16":
        return np.clip(np.round(wave * 32767.0), -32768, 32767).astype(np.int16)
    if dtype == "float32":
        return wave.astype(np.float32)
    raise ValueError(f"Unsupported dtype: {dtype}")


def _make_speech_like(
    sample_rate: int,
    *,
    duration_s: float = 0.03,
    rms_target: float = 0.10,
    dtype: str = "int16",
) -> np.ndarray:
    n = int(round(sample_rate * duration_s))
    t = np.arange(n, dtype=np.float64) / float(sample_rate)
    sig = (
        0.55 * np.sin(2.0 * np.pi * 190.0 * t)
        + 0.35 * np.sin(2.0 * np.pi * 620.0 * t)
        + 0.25 * np.sin(2.0 * np.pi * 1450.0 * t)
        + 0.15 * np.sin(2.0 * np.pi * 2600.0 * t)
    )
    cur_rms = float(np.sqrt(np.mean(sig * sig)))
    sig = sig * (rms_target / max(cur_rms, 1e-9))
    if dtype == "int16":
        return np.clip(np.round(sig * 32767.0), -32768, 32767).astype(np.int16)
    return sig.astype(np.float32)


def _assert_valid_frame_schema(frame: dict[str, Any], *, expected_source: str | None = None) -> None:
    assert frame["type"] == "ui.audio_level"
    if expected_source is not None:
        assert frame["source"] == expected_source
    else:
        assert frame["source"] in {"mic", "tts", "idle"}
    assert isinstance(frame["ts_ms"], int)
    assert isinstance(frame["speaking"], bool)
    for key in ("level", "peak"):
        val = frame[key]
        assert isinstance(val, (int, float))
        assert np.isfinite(val)
        assert 0.0 <= val <= 1.0
        assert round(val, 3) == val
    bands = frame["bands"]
    assert isinstance(bands, list)
    assert len(bands) == 8
    for b in bands:
        assert isinstance(b, (int, float))
        assert np.isfinite(b)
        assert 0.0 <= b <= 1.0
        assert round(b, 3) == b


@pytest.mark.parametrize("sample_rate", [16000, 24000])
@pytest.mark.parametrize("pcm_dtype", ["int16", "float32"])
@pytest.mark.parametrize("container", ["bytes", "bytearray", "memoryview", "ndarray"])
def test_audio_meter_int16_and_float32_buffer_types(
    sample_rate: int,
    pcm_dtype: str,
    container: str,
) -> None:
    meter = AudioMeter()
    arr = _make_speech_like(sample_rate, duration_s=0.03, rms_target=0.12, dtype=pcm_dtype)
    raw = arr.tobytes()

    if container == "bytes":
        payload: Any = raw
    elif container == "bytearray":
        payload = bytearray(raw)
    elif container == "memoryview":
        payload = memoryview(raw)
    else:
        payload = arr

    source = "mic" if sample_rate == 16000 else "tts"
    frame = meter.process(
        payload,
        sample_rate=sample_rate,
        source=source,
        pcm_dtype=pcm_dtype,
        now_ms=1000.0,
    )
    assert frame is not None
    _assert_valid_frame_schema(frame, expected_source=source)
    assert frame["speaking"] is True
    assert frame["level"] > 0.0
    assert frame["peak"] >= frame["level"]


def test_audio_meter_empty_undersized_odd_bytes_and_nonfinite() -> None:
    meter = AudioMeter()

    # Empty and undersized buffers must return None without raising
    assert meter.process(b"", sample_rate=16000, pcm_dtype="int16", now_ms=100.0) is None
    assert meter.process(b"\x01", sample_rate=16000, pcm_dtype="int16", now_ms=140.0) is None
    assert meter.process(bytearray(1), sample_rate=16000, pcm_dtype="int16", now_ms=180.0) is None
    assert meter.process(memoryview(b"\x01"), sample_rate=16000, pcm_dtype="int16", now_ms=220.0) is None
    assert meter.process(b"\x01\x02\x03", sample_rate=24000, pcm_dtype="float32", now_ms=260.0) is None
    assert meter.process(np.array([], dtype=np.int16), sample_rate=16000, pcm_dtype="int16", now_ms=300.0) is None
    assert meter.process(np.array([], dtype=np.float32), sample_rate=24000, pcm_dtype="float32", now_ms=340.0) is None

    # Trailing unaligned remainder bytes should truncate safely
    valid_i16 = _make_speech_like(16000, dtype="int16").tobytes() + b"\x7f"
    f_i16 = meter.process(valid_i16, sample_rate=16000, pcm_dtype="int16", now_ms=400.0)
    assert f_i16 is not None
    _assert_valid_frame_schema(f_i16)

    valid_f32 = _make_speech_like(24000, dtype="float32").tobytes() + b"\x01\x02\x03"
    f_f32 = meter.process(valid_f32, sample_rate=24000, pcm_dtype="float32", now_ms=450.0)
    assert f_f32 is not None
    _assert_valid_frame_schema(f_f32)

    # NaN / +Inf / -Inf in float32 must sanitize cleanly and never poison AGC/EMA state
    bad = np.array([0.1, np.nan, np.inf, -np.inf] * 120, dtype=np.float32)
    f_bad = meter.process(bad, sample_rate=24000, source="tts", pcm_dtype="float32", now_ms=500.0)
    if f_bad is not None:
        _assert_valid_frame_schema(f_bad)

    f_bad_bytes = meter.process(bad.tobytes(), sample_rate=24000, source="tts", pcm_dtype="float32", now_ms=550.0)
    if f_bad_bytes is not None:
        _assert_valid_frame_schema(f_bad_bytes)

    good = _make_speech_like(24000, rms_target=0.12, dtype="float32")
    f_after = meter.process(good, sample_rate=24000, source="tts", pcm_dtype="float32", now_ms=600.0)
    assert f_after is not None
    _assert_valid_frame_schema(f_after, expected_source="tts")
    assert f_after["speaking"] is True
    assert 0.1 <= f_after["level"] <= 1.0


def test_audio_meter_input_buffer_immutability() -> None:
    meter = AudioMeter()

    arr_i16 = _make_speech_like(16000, dtype="int16")
    snap_i16 = arr_i16.copy()
    meter.process(arr_i16, sample_rate=16000, pcm_dtype="int16", now_ms=100.0)
    assert np.array_equal(arr_i16, snap_i16)

    arr_f32 = _make_speech_like(24000, dtype="float32")
    arr_f32[0] = np.nan
    arr_f32[1] = np.inf
    snap_f32 = arr_f32.copy()
    meter.process(arr_f32, sample_rate=24000, pcm_dtype="float32", now_ms=150.0)
    assert np.array_equal(arr_f32, snap_f32, equal_nan=True)

    ro = _make_speech_like(16000, dtype="float32")
    ro.flags.writeable = False
    f_ro = meter.process(ro, sample_rate=16000, pcm_dtype="float32", now_ms=200.0)
    assert f_ro is not None

    ba = bytearray(_make_speech_like(16000, dtype="int16").tobytes())
    ba_copy = bytes(ba)
    meter.process(ba, sample_rate=16000, pcm_dtype="int16", now_ms=250.0)
    assert bytes(ba) == ba_copy


def test_audio_meter_speech_rms_mapping_and_noise_floor() -> None:
    meter = AudioMeter()

    # Very quiet background below noise_floor (0.006) stays gated when idle
    quiet = _make_tone(300.0, 16000, amplitude=0.002, dtype="float32")
    for idx in range(5):
        out = meter.process(quiet, sample_rate=16000, pcm_dtype="float32", now_ms=100.0 + idx * 40.0)
        assert out is None

    # Typical conversational speech (~0.08 - 0.14 RMS) maps into 0.25 - 0.92
    for rms in (0.06, 0.12):
        meter.reset()
        speech = _make_speech_like(16000, rms_target=rms, dtype="int16")
        last = None
        for idx in range(5):
            last = meter.process(speech, sample_rate=16000, pcm_dtype="int16", now_ms=500.0 + idx * 40.0)
        assert last is not None
        _assert_valid_frame_schema(last)
        assert last["speaking"] is True
        assert 0.25 <= last["level"] <= 0.92


@pytest.mark.parametrize("sample_rate", [16000, 24000])
def test_audio_meter_8_band_formant_response(sample_rate: int) -> None:
    meter = AudioMeter(attack_alpha=0.85, release_alpha=0.5)

    # Low-frequency 200 Hz tone should peak in lower formant bands
    low_tone = _make_tone(200.0, sample_rate, duration_s=0.04, amplitude=0.20, dtype="float32")
    low_frame = None
    for idx in range(5):
        low_frame = meter.process(low_tone, sample_rate=sample_rate, pcm_dtype="float32", now_ms=100.0 + idx * 40.0)
    assert low_frame is not None
    _assert_valid_frame_schema(low_frame)
    low_bands = low_frame["bands"]
    assert max(low_bands[:3]) > max(low_bands[5:])

    # High-frequency 2500 Hz tone should peak in higher formant bands
    meter.reset()
    high_tone = _make_tone(2500.0, sample_rate, duration_s=0.04, amplitude=0.20, dtype="float32")
    high_frame = None
    for idx in range(5):
        high_frame = meter.process(high_tone, sample_rate=sample_rate, pcm_dtype="float32", now_ms=500.0 + idx * 40.0)
    assert high_frame is not None
    _assert_valid_frame_schema(high_frame)
    high_bands = high_frame["bands"]
    assert max(high_bands[5:]) > max(high_bands[:3])
    assert int(np.argmax(high_bands)) > int(np.argmax(low_bands))


def test_audio_meter_silence_gating_and_flush_idle() -> None:
    meter = AudioMeter(min_interval_ms=28.0)
    speech = _make_speech_like(16000, rms_target=0.12, dtype="int16")
    silence = np.zeros(320, dtype=np.int16)

    # When already idle, flush_idle returns None
    assert meter.flush_idle(now_ms=50.0) is None

    f1 = meter.process(speech, sample_rate=16000, pcm_dtype="int16", now_ms=100.0)
    assert f1 is not None and f1["speaking"] is True and f1["level"] > 0.0

    f2 = meter.process(speech, sample_rate=16000, pcm_dtype="int16", now_ms=140.0)
    assert f2 is not None and f2["speaking"] is True

    # Active -> silent transition: smooth level decays across release frames,
    # then emits exactly ONE clean zero-decay frame (bypassing min_interval_ms),
    # and returns None for all subsequent silent frames.
    decay_frames = []
    t_now = 150.0
    for _ in range(40):
        res = meter.process(silence, sample_rate=16000, pcm_dtype="int16", now_ms=t_now)
        if res is not None:
            decay_frames.append(res)
            if not res["speaking"]:
                break
        t_now += 10.0  # < 28 ms step verifies zero-decay frame bypasses rate limit

    assert decay_frames, "Expected zero-decay frame on active -> silent transition"
    f_decay = decay_frames[-1]
    _assert_valid_frame_schema(f_decay)
    assert f_decay["speaking"] is False
    assert f_decay["level"] == 0.0
    assert f_decay["peak"] == 0.0
    assert f_decay["bands"] == [0.0] * 8

    # Subsequent silent frames return None until active again
    for i in range(1, 6):
        assert meter.process(silence, sample_rate=16000, pcm_dtype="int16", now_ms=t_now + i * 40.0) is None

    # Resume speech
    f_resume = meter.process(speech, sample_rate=16000, pcm_dtype="int16", now_ms=t_now + 300.0)
    assert f_resume is not None and f_resume["speaking"] is True and f_resume["level"] > 0.0

    # flush_idle emits one clean zero-decay frame immediately, then None
    flushed = meter.flush_idle(source="idle", now_ms=t_now + 310.0)
    assert flushed is not None
    _assert_valid_frame_schema(flushed, expected_source="idle")
    assert flushed["speaking"] is False
    assert flushed["level"] == 0.0
    assert flushed["peak"] == 0.0
    assert flushed["bands"] == [0.0] * 8
    assert meter.flush_idle(source="idle", now_ms=t_now + 350.0) is None


def test_audio_meter_rate_limiting() -> None:
    meter = AudioMeter(min_interval_ms=28.0)
    speech = _make_speech_like(16000, rms_target=0.12, dtype="int16")

    assert meter.process(speech, sample_rate=16000, now_ms=1000.0) is not None
    assert meter.process(speech, sample_rate=16000, now_ms=1010.0) is None
    assert meter.process(speech, sample_rate=16000, now_ms=1027.9) is None
    assert meter.process(speech, sample_rate=16000, now_ms=1028.0) is not None
    assert meter.process(speech, sample_rate=16000, now_ms=1040.0) is None
    assert meter.process(speech, sample_rate=16000, now_ms=1056.0) is not None


def test_audio_meter_performance_sub_millisecond() -> None:
    meter = AudioMeter(min_interval_ms=28.0)
    speech = _make_speech_like(16000, duration_s=0.02, rms_target=0.12, dtype="int16")

    now_ms = 100.0
    for _ in range(25):
        meter.process(speech, sample_rate=16000, pcm_dtype="int16", now_ms=now_ms)
        now_ms += 30.0

    batch_avgs_ms: list[float] = []
    for _ in range(3):
        n_frames = 300
        t0 = time.perf_counter()
        for _ in range(n_frames):
            meter.process(speech, sample_rate=16000, pcm_dtype="int16", now_ms=now_ms)
            now_ms += 30.0
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        batch_avgs_ms.append(elapsed_ms / n_frames)

    assert min(batch_avgs_ms) < 0.3, f"Expected <0.3ms/frame best batch, got {batch_avgs_ms}"
    assert (sum(batch_avgs_ms) / len(batch_avgs_ms)) < 1.0


def test_audio_meter_thread_safety() -> None:
    meter = AudioMeter(min_interval_ms=28.0)
    speech = _make_speech_like(16000, rms_target=0.12, dtype="int16")
    silence = np.zeros(320, dtype=np.int16)
    errors: list[BaseException] = []
    frames: list[dict[str, Any]] = []
    lock = threading.Lock()

    def worker(tid: int) -> None:
        try:
            for i in range(200):
                if i % 15 == 0:
                    res = meter.flush_idle()
                elif i % 3 == 0:
                    res = meter.process(silence, sample_rate=16000, source="mic")
                else:
                    res = meter.process(speech, sample_rate=16000, source="mic")
                if res is not None:
                    with lock:
                        frames.append(res)
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)

    assert not errors
    for f in frames:
        _assert_valid_frame_schema(f)


async def test_zero_logging_and_windriver_ui_audio_level_threadsafe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    trace_file = tmp_path / "trace.jsonl"
    monkeypatch.setattr(telemetry, "_default_trace", telemetry.TraceLogger(log_file=trace_file))

    received: list[dict[str, Any]] = []
    both_received = asyncio.Event()

    async def mock_driver(ws) -> None:
        await ws.send(json.dumps({"event": "driver.ready", "data": {"indexed_apps": 10}}))
        async for raw in ws:
            msg = json.loads(raw)
            received.append(msg)
            if len(received) >= 2:
                both_received.set()

    server = await websockets.serve(mock_driver, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    client = WinDriverClient(url=f"ws://127.0.0.1:{port}", timeout_s=5.0)
    meter = AudioMeter()
    speech = _make_speech_like(16000, rms_target=0.12, dtype="int16")

    caplog.set_level(logging.DEBUG)
    try:
        await client.connect()
        frame1 = meter.process(speech, sample_rate=16000, source="mic", now_ms=100.0)
        assert frame1 is not None
        client.ui_audio_level(frame1)

        # Cross-thread fire-and-forget from a non-event-loop worker thread (simulating PortAudio C callback)
        frame2 = meter.process(speech, sample_rate=16000, source="tts", now_ms=140.0)
        assert frame2 is not None
        thread_err: list[BaseException] = []

        def bg_emit() -> None:
            try:
                client.ui_audio_level(frame2)
            except BaseException as exc:  # pragma: no cover
                thread_err.append(exc)

        t = threading.Thread(target=bg_emit)
        t.start()
        t.join(timeout=2.0)
        assert not thread_err

        await asyncio.wait_for(both_received.wait(), timeout=2.0)
        assert len(received) == 2
        for idx, expected in enumerate((frame1, frame2)):
            msg = received[idx]
            assert "id" not in msg or msg["id"] is None
            assert msg["method"] == "ui.audio_level"
            assert msg["params"] == expected

        # Verify zero trace.jsonl / app-logger spam from AudioMeter & ui_audio_level
        assert not trace_file.exists() or trace_file.read_text(encoding="utf-8") == ""
        for rec in caplog.records:
            if rec.name.startswith("websockets"):
                continue
            text = rec.getMessage()
            assert "ui.audio_level" not in text
            assert "audio_meter" not in text.lower()
    finally:
        await client.close()
        server.close()
        await server.wait_closed()

    # Calling ui_audio_level after close must be a safe fire-and-forget no-op
    client.ui_audio_level({"type": "ui.audio_level", "source": "idle", "level": 0.0, "peak": 0.0, "bands": [0.0] * 8, "speaking": False, "ts_ms": 0})


def test_audio_meter_typed_memoryview_float32_regression() -> None:
    """Regression: typed non-byte memoryview with pcm_dtype='float32' must not raise ValueError."""
    meter = AudioMeter()

    # Exact reproducer: 3 int16 elements (6 bytes -> 1 float32 + 2 remainder bytes)
    mv_small = memoryview(np.ones(3, dtype=np.int16))
    out_small = meter.process(mv_small, sample_rate=16000, pcm_dtype="float32", now_ms=100.0)
    if out_small is not None:
        _assert_valid_frame_schema(out_small)

    # Non-byte-aligned typed int16 memoryview wrapping valid float32 speech -> must produce valid frame
    speech_f32 = _make_speech_like(16000, rms_target=0.12, dtype="float32")
    backed = np.concatenate([np.frombuffer(speech_f32.tobytes(), dtype=np.int16), np.array([1], dtype=np.int16)])
    mv_speech = memoryview(backed)
    assert mv_speech.format != "B"
    out_speech = meter.process(mv_speech, sample_rate=16000, pcm_dtype="float32", now_ms=200.0)
    assert out_speech is not None
    _assert_valid_frame_schema(out_speech)
    assert out_speech["speaking"] is True


def test_audio_meter_extreme_finite_float32_no_warning_or_agc_poison() -> None:
    """Regression: extreme finite float32 (1e25) must not emit RuntimeWarning or poison AGC."""
    meter = AudioMeter(min_interval_ms=28.0)
    extreme = np.full(480, 1e25, dtype=np.float32)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", RuntimeWarning)
        f_ext = meter.process(extreme, sample_rate=24000, source="tts", pcm_dtype="float32", now_ms=100.0)

    runtime_warns = [w for w in caught if issubclass(w.category, RuntimeWarning)]
    assert not runtime_warns, f"Unexpected RuntimeWarnings: {[str(w.message) for w in runtime_warns]}"
    if f_ext is not None:
        _assert_valid_frame_schema(f_ext, expected_source="tts")

    speech = _make_speech_like(24000, rms_target=0.12, dtype="float32")
    recovered = None
    for idx in range(5):
        res = meter.process(speech, sample_rate=24000, source="tts", pcm_dtype="float32", now_ms=200.0 + idx * 40.0)
        if res is not None and res["speaking"]:
            recovered = res
    assert recovered is not None, "AGC poisoned after extreme finite float32 input"
    _assert_valid_frame_schema(recovered, expected_source="tts")
    assert 0.25 <= recovered["level"] <= 0.92


def test_audio_stream_barge_in_flush_ordering_regression(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: flush_playback during _spk_cb must never leave a trailing PCM chunk after None."""
    from voice.audio_stream import AudioStreamManager, PLAYBACK_BLOCK_SAMPLES

    captured_spk_cb: list[Any] = []

    class _FakeStream:
        def __init__(self, *args: Any, callback: Any = None, dtype: str = "float32", **kwargs: Any) -> None:
            if dtype == "int16" and callback is not None:
                captured_spk_cb.append(callback)

        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

        def close(self) -> None:
            pass

    fake_sd = types.SimpleNamespace(
        InputStream=_FakeStream,
        OutputStream=_FakeStream,
        check_input_settings=lambda **kw: None,
        query_devices=lambda **kw: {"default_samplerate": 16000},
    )
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    events: list[bytes | None] = []
    mgr = AudioStreamManager(
        echo_gate=True,
        dsp_enabled=False,
        on_playback_pcm=lambda chunk, sr: events.append(chunk),
    )
    loop = asyncio.new_event_loop()
    try:
        mgr.start(loop=loop)
        assert len(captured_spk_cb) == 1
        spk_cb = captured_spk_cb[0]

        mgr.enqueue_playback(b"\x10\x00" * PLAYBACK_BLOCK_SAMPLES)

        flush_done = threading.Event()
        flush_thread = threading.Thread(target=lambda: (mgr.flush_playback(), flush_done.set()))

        class _HookedOutData:
            def __init__(self) -> None:
                self._arr = np.zeros((PLAYBACK_BLOCK_SAMPLES, 1), dtype=np.int16)

            def __setitem__(self, key: Any, value: Any) -> None:
                self._arr[key] = value
                if not flush_thread.is_alive() and not flush_done.is_set():
                    flush_thread.start()
                    flush_done.wait(timeout=0.05)

        spk_cb(_HookedOutData(), PLAYBACK_BLOCK_SAMPLES, None, None)
        if flush_thread.is_alive():
            flush_thread.join(timeout=2.0)

        assert None in events, f"Expected None idle signal on flush_playback, got {events!r}"
        assert events[-1] is None, f"Trailing playback chunk emitted after None: {events!r}"
    finally:
        mgr.stop()
        loop.close()

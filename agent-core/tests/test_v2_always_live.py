import asyncio
from unittest.mock import AsyncMock, MagicMock

import numpy as np

from brain.live_session import HybridVadGate, LiveSessionManager, build_live_config
from config import Config
from voice.audio_stream import AudioStreamManager, SpeechDsp


def test_hybrid_vad_preroll_stream_and_zero_silence_waste() -> None:
    gate = HybridVadGate(speech_threshold_rms=0.05, end_silence_frames=3, preroll_chunks=4)
    silence = np.zeros(320, dtype=np.int16).tobytes()
    speech = (np.ones(320, dtype=np.int16) * 8000).tobytes()

    # Idle: ZERO packets emitted while accumulating pre-roll
    for _ in range(5):
        chunks, end = gate.process(silence)
        assert chunks == []
        assert end is False

    # Speech onset: flushes 4 pre-roll chunks + current speech chunk
    chunks, end = gate.process(speech)
    assert len(chunks) == 5
    assert end is False

    # End of speech: 3 silent frames trigger single audio_stream_end=True
    for i in range(3):
        chunks, end = gate.process(silence)
        assert end is (i == 2)

    # Back to idle: ZERO packets emitted again
    chunks, end = gate.process(silence)
    assert chunks == []
    assert end is False


def test_non_breaking_echo_gate_returns_none_and_flushes_on_barge_in() -> None:
    mgr = AudioStreamManager(echo_gate=True)
    mgr.enqueue_playback(bytes(4800))
    quiet = (np.ones(320, dtype=np.int16) * 200).tobytes()
    loud = (np.ones(320, dtype=np.int16) * 14000).tobytes()

    # Quiet while playing -> returns None (ZERO dead bytes sent)
    assert mgr.filter_mic_chunk(quiet) is None

    # 3 consecutive loud frames -> flushes playback and lets barge-in through
    assert mgr.filter_mic_chunk(loud) is None
    assert mgr.filter_mic_chunk(loud) is None
    assert mgr.filter_mic_chunk(loud) == loud
    assert mgr.buffered_bytes == 0


def test_speech_dsp_resample_and_agc() -> None:
    dsp = SpeechDsp()
    sig_48k = np.sin(np.linspace(0, 20 * np.pi, 960, dtype=np.float32)) * 0.05
    sig_16k = dsp.resample_to_16k(sig_48k, 48000)
    assert sig_16k.size == 320
    out = dsp.process_float32(sig_16k)
    assert out.shape == (320,)
    assert float(np.max(np.abs(out))) <= 1.0


def test_v2_live_config_invariants() -> None:
    cfg = build_live_config()
    assert cfg.input_audio_transcription is not None
    assert cfg.output_audio_transcription is not None
    assert cfg.session_resumption is not None
    assert cfg.context_window_compression is not None
    assert cfg.realtime_input_config is not None


async def test_session_resumption_handle_and_tool_cancellation() -> None:
    cfg = Config(gemini_api_key="test-key")
    executor = MagicMock()
    executor.mcp_bridge = None
    in_txs: list[str] = []
    out_txs: list[str] = []
    flushed = []

    mgr = LiveSessionManager(
        cfg,
        executor,
        on_text=out_txs.append,
        on_input_text=in_txs.append,
        on_interrupted=lambda: flushed.append(True),
    )

    resp = MagicMock()
    resp.session_resumption_update = MagicMock(new_handle="handle_abc123")
    resp.tool_call_cancellation = MagicMock(ids=["tc_1"])
    resp.tool_call = None
    resp.server_content = MagicMock(
        interrupted=True,
        input_transcription=MagicMock(text="open WhatsApp"),
        output_transcription=MagicMock(text="Opening WhatsApp"),
        model_turn=None,
    )

    slow_task = asyncio.create_task(asyncio.sleep(10))
    mgr._tool_tasks["tc_1"] = slow_task
    mgr._process_response(MagicMock(), resp)

    assert mgr.resume_handle == "handle_abc123"
    assert in_txs == ["open WhatsApp"]
    assert out_txs == ["Opening WhatsApp"]
    assert flushed == [True]
    await asyncio.sleep(0.01)
    assert slow_task.cancelled()


def test_vad_does_not_chop_300ms_comma_pause() -> None:
    gate = HybridVadGate(speech_threshold_rms=0.05, end_silence_frames=26, preroll_chunks=4)  # 520 ms
    silence = np.zeros(320, dtype=np.int16).tobytes()
    speech = (np.ones(320, dtype=np.int16) * 8000).tobytes()

    # Speech starts
    gate.process(speech)
    # 15 frames * 20 ms = 300 ms comma pause -> MUST NOT end turn
    for _ in range(15):
        _, end = gate.process(silence)
        assert end is False

    # Resume speaking -> resets silence counter
    gate.process(speech)

    # Now 26 frames * 20 ms = 520 ms end-of-utterance pause -> MUST emit exactly one end
    ends = [gate.process(silence)[1] for _ in range(26)]
    assert sum(ends) == 1
    assert ends[-1] is True


async def test_parent_pid_watchdog_exits_when_parent_dead() -> None:
    from daemon import watch_parent_pid

    ev = asyncio.Event()
    # PID 99999999 does not exist -> watchdog sets shutdown_event immediately
    await asyncio.wait_for(watch_parent_pid(99999999, ev, interval_s=0.05), timeout=1.0)
    assert ev.is_set()

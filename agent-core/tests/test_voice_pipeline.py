import numpy as np

from voice.audio_stream import AudioStreamManager
from voice.vad_stt import LocalVoicePipeline


def test_audio_ring_buffer_and_fast_barge_in_flush() -> None:
    mgr = AudioStreamManager(echo_gate=True)
    chunk = (np.ones(2400, dtype=np.int16) * 500).tobytes()
    mgr.enqueue_playback(chunk)
    assert mgr.buffered_bytes == len(chunk)
    assert mgr.is_playing_audio is True

    flush_ms = mgr.flush_playback()
    assert mgr.buffered_bytes == 0
    assert flush_ms < 5.0


def test_echo_gate_suppresses_low_rms_and_allows_high_rms_barge_in() -> None:
    mgr = AudioStreamManager(echo_gate=True)
    mgr.enqueue_playback(bytes(4800))  # active speaker playback

    quiet_mic = (np.ones(640, dtype=np.int16) * 500).tobytes()  # low RMS (~0.015)
    gated_quiet = mgr.process_mic_chunk(quiet_mic)
    assert gated_quiet == bytes(len(quiet_mic))  # suppressed to silence

    loud_mic = (np.ones(640, dtype=np.int16) * 12000).tobytes()  # high RMS (~0.36)
    # v2.0.0 requires 3 consecutive loud frames to prevent speaker-pop false barge-in
    assert mgr.process_mic_chunk(loud_mic) == bytes(len(loud_mic))
    assert mgr.process_mic_chunk(loud_mic) == bytes(len(loud_mic))
    gated_loud = mgr.process_mic_chunk(loud_mic)
    assert gated_loud == loud_mic  # barge-in allowed through


def test_echo_gate_disabled_passes_all_audio() -> None:
    mgr = AudioStreamManager(echo_gate=False)
    mgr.enqueue_playback(bytes(4800))
    quiet_mic = (np.ones(640, dtype=np.int16) * 500).tobytes()
    assert mgr.process_mic_chunk(quiet_mic) == quiet_mic


def test_local_voice_pipeline_defaults_to_cpu() -> None:
    pipe = LocalVoicePipeline(preset="moonshine_tiny", num_threads=4)
    assert pipe.preset == "moonshine_tiny"
    assert pipe.is_ready is False
    assert pipe.is_listening is False

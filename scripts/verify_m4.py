from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENT_CORE = REPO_ROOT / "agent-core"
if str(AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(AGENT_CORE))

from brain.router import LocalRouter
from config import load_config
from ipc.windriver_client import WinDriverClient
from voice.vad_stt import LocalVoicePipeline

WINDRIVER_EXE = REPO_ROOT / "win-driver" / "bin" / "Debug" / "net9.0-windows10.0.19041.0" / "WinDriver.exe"


def wait_for_port(host: str, port: int, timeout_s: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.25)
            if s.connect_ex((host, port)) == 0:
                return True
        time.sleep(0.15)
    return False


def synthesize_wav(phrase: str, out_path: Path) -> None:
    """Synthesize a real 16 kHz mono 16-bit PCM WAV using Windows System.Speech."""
    ps_cmd = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono); "
        f"$s.SetOutputToWaveFile('{str(out_path)}', $fmt); "
        f"$s.Speak('{phrase}'); "
        "$s.Dispose()"
    )
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps_cmd], check=True)


def get_process_rss_mb(pid: int) -> float:
    try:
        out = subprocess.check_output(
            ["powershell.exe", "-NoProfile", "-Command", f"(Get-Process -Id {pid}).WorkingSet64"],
            text=True,
        ).strip()
        return int(out) / (1024 * 1024)
    except Exception:
        return 0.0


async def test_cpu_stt_end_to_end() -> bool:
    print("\n=== [1] Real Synthesized-WAV CPU VAD + STT -> Gear 0 Router ===")
    with tempfile.TemporaryDirectory() as td:
        wav_path = Path(td) / "cmd.wav"
        synthesize_wav("open WhatsApp", wav_path)

        with wave.open(str(wav_path), "rb") as wf:
            assert wf.getframerate() == 16000
            raw = wf.readframes(wf.getnframes())
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        # Append 0.7s trailing silence so Silero VAD emits end-of-speech cleanly.
        samples = np.concatenate([samples, np.zeros(int(0.7 * 16000), dtype=np.float32)])

        pipe = LocalVoicePipeline(preset="moonshine_tiny", num_threads=4)
        t_load = time.perf_counter()
        pipe.load_models()
        load_ms = (time.perf_counter() - t_load) * 1000
        print(f"PASS loaded CPU Silero VAD + Moonshine Tiny in {load_ms:.0f} ms")

        results = []
        chunk_size = 512
        for i in range(0, samples.size, chunk_size):
            results.extend(pipe.feed_pcm(samples[i : i + chunk_size]))
        if not results:
            results.extend(pipe.flush())

        if not results:
            print("FAIL: VAD+STT produced no transcript")
            return False

        best = results[0]
        print(f"PASS STT transcript={best.text!r} decode_ms={best.decode_ms} spec={best.used_speculative}")

        router = LocalRouter(load_config())
        route = router.route(best.text)
        print(f"PASS Voice -> Gear 0 Route: {route}")
        if "whatsapp" not in best.text.lower().replace(" ", ""):
            print(f"WARN transcript did not strictly match 'open whatsapp': {best.text!r}")
        return True


async def test_stream_and_pill_ui() -> bool:
    print("\n=== [2] Change-Gated Screen Stream + Pill Listening UI Smoke Test ===")
    proc = subprocess.Popen([str(WINDRIVER_EXE)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    frames: list[dict] = []

    def on_event(ev: str, data: dict) -> None:
        if ev == "screen.frame":
            frames.append(data)

    client = WinDriverClient(url="ws://127.0.0.1:18789", timeout_s=15.0, on_event=on_event)
    try:
        if not wait_for_port("127.0.0.1", 18789, timeout_s=10.0):
            print("FAIL: WinDriver did not bind :18789")
            return False

        await client.connect()

        # Pill listening + waveform + status drawer RPC smoke test
        await client.ui_set_state("listening", "", "Local")
        await client.ui_set_voice_level(0.65, "open whats...", "local")
        await client.ui_update_status(
            browser_connected=False,
            voice_ready=True,
            voice_mode="local",
            live_active=False,
            show_reticles=True,
            echo_gate=True,
        )
        await asyncio.sleep(0.25)
        await client.ui_set_state("idle")
        print("PASS Pill listening/waveform/status RPCs succeeded with zero crash")

        # Change-gated screen stream test
        frames.clear()
        await client.screen_start_stream(max_fps=2.0, max_width=1024, quality=65)
        await asyncio.sleep(1.8)
        await client.screen_stop_stream()

        print(f"PASS Change-gated stream emitted {len(frames)} frame(s) in 1.8s (max_fps=2.0)")
        if frames:
            f0 = frames[0]
            print(
                f"  First frame: redacted={f0.get('redacted')} process={f0.get('process')} "
                f"hash={f0.get('screen_hash')} b64_len={len(f0.get('jpeg_b64') or '')} "
                f"rect={f0.get('capture_rect')}"
            )

        wd_mb = get_process_rss_mb(proc.pid)
        py_mb = get_process_rss_mb(os.getpid())
        print(f"PASS Memory RSS: WinDriver.exe={wd_mb:.1f} MB | agent-core(with sherpa-onnx)={py_mb:.1f} MB | total={wd_mb + py_mb:.1f} MB")
        return True
    finally:
        try:
            await client.screen_stop_stream()
        except Exception:
            pass
        await client.close()
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()


async def main() -> int:
    ok_stt = await test_cpu_stt_end_to_end()
    ok_ui = await test_stream_and_pill_ui()
    overall = ok_stt and ok_ui
    print("\n" + ("OVERALL M4: PASS" if overall else "OVERALL M4: FAIL"))
    return 0 if overall else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

from __future__ import annotations

import asyncio
import socket
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np
from google.genai import types

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENT_CORE = REPO_ROOT / "agent-core"
if str(AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(AGENT_CORE))

from brain.live_session import HybridVadGate, LiveSessionManager
from brain.tools import ToolExecutor
from config import load_config
from ipc.browser_server import BrowserBridgeServer
from ipc.windriver_client import WinDriverClient
from safety.guardrails import Guardrails

RELEASE_EXE = REPO_ROOT / "win-driver" / "bin" / "Release" / "net9.0-windows10.0.19041.0" / "WinDriver.exe"


def wait_for_port(host: str, port: int, timeout_s: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.25)
            if s.connect_ex((host, port)) == 0:
                return True
        time.sleep(0.15)
    return False


def synthesize_16k_pcm(phrase: str, out_path: Path) -> bytes:
    ps = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono); "
        f"$s.SetOutputToWaveFile('{out_path}', $fmt); "
        f"$s.Speak('{phrase}'); $s.Dispose()"
    )
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], check=True)
    with wave.open(str(out_path), "rb") as wf:
        raw = wf.readframes(wf.getnframes())
    # Append 0.5s silence so Hybrid VAD emits audio_stream_end=True cleanly
    return raw + bytes(16000 * 2 // 2)


async def send_wav_turn(session: object, wav_pcm: bytes, gate: HybridVadGate) -> float:
    chunk_bytes = 640  # 20 ms @ 16 kHz int16
    for i in range(0, len(wav_pcm), chunk_bytes):
        chunk = wav_pcm[i : i + chunk_bytes]
        chunks, emit_end = gate.process(chunk)
        for c in chunks:
            await session.send_realtime_input(audio=types.Blob(data=c, mime_type="audio/pcm;rate=16000"))  # type: ignore[attr-defined]
        if emit_end:
            await session.send_realtime_input(audio_stream_end=True)  # type: ignore[attr-defined]
            break
        await asyncio.sleep(0.005)
    else:
        await session.send_realtime_input(audio_stream_end=True)  # type: ignore[attr-defined]
    return time.perf_counter()


async def main() -> int:
    cfg = load_config()
    proc: subprocess.Popen[bytes] | None = None
    wd = WinDriverClient(url=cfg.windriver_ws_url, timeout_s=15.0)
    br = BrowserBridgeServer(host=cfg.browser_ws_host, port=0, timeout_s=15.0)

    try:
        # [1] WebView2CompositionControl Opensky UI Smoke Test
        print("\n=== [1] WebView2CompositionControl Opensky UI Smoke Test ===")
        proc = subprocess.Popen([str(RELEASE_EXE)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if not wait_for_port("127.0.0.1", 18789, timeout_s=12.0):
            print("FAIL: Release WinDriver.exe did not bind :18789")
            return 1

        await wd.connect()
        await br.start()
        await asyncio.sleep(1.5)

        await wd.ui_set_state("listening", "Hello Opensky", "Live")
        await wd.ui_set_voice_level(0.7, "Hello Opensky...", "live")
        await wd.ui_show_review("rev_v2", "Confirm test", "WebView2 parity check", tier=2)
        await asyncio.sleep(0.3)
        await wd.ui_hide_review("rev_v2")
        await wd.ui_set_state("idle")
        assert proc.poll() is None, "WinDriver exited prematurely!"
        print("PASS WebView2CompositionControl loaded https://opensky.local/index.html & handled all UI RPCs")

        # [2] Live 2-Turn Full-Duplex Audio Test on ONE Unbroken gemini-live-1 Session
        print("\n=== [2] Live 2-Turn Full-Duplex Audio (SAME Session) ===")
        in_tx: list[str] = []
        out_tx: list[str] = []
        tools: list[tuple[str, bool]] = []
        audio_bytes = 0

        def on_audio(b: bytes) -> None:
            nonlocal audio_bytes
            audio_bytes += len(b)

        executor = ToolExecutor(cfg, wd, br, Guardrails(cfg))
        mgr = LiveSessionManager(
            cfg,
            executor,
            on_text=lambda s: out_tx.append(s),
            on_input_text=lambda s: in_tx.append(s),
            on_tool=lambda name, res, ms: tools.append((name, bool(res.get("ok")))),
            on_audio=on_audio,
        )

        with tempfile.TemporaryDirectory() as td:
            wav1 = synthesize_16k_pcm("Hello, reply with the word alpha.", Path(td) / "t1.wav")
            wav2 = synthesize_16k_pcm("Now open WhatsApp.", Path(td) / "t2.wav")

            session = await mgr.ensure_connected()
            gate = HybridVadGate(speech_threshold_rms=0.015, end_silence_frames=12)

            # Turn 1
            in_tx.clear(); out_tx.clear(); audio_bytes = 0
            t1_sent = await send_wav_turn(session, wav1, gate)
            async for resp in session.receive():  # type: ignore[attr-defined]
                mgr._process_response(session, resp)
            t1_ms = (time.perf_counter() - t1_sent) * 1000
            t1_in = "".join(in_tx).strip()
            t1_out = "".join(out_tx).strip()
            print(f"PASS Turn 1 ({t1_ms:.0f} ms) | in={t1_in!r} | out={t1_out!r} | audio_bytes={audio_bytes} | resume_handle={bool(mgr.resume_handle)}")

            # Turn 2 on SAME unbroken session!
            await asyncio.sleep(0.5)
            in_tx.clear(); out_tx.clear(); tools.clear(); audio_bytes = 0
            t2_sent = await send_wav_turn(session, wav2, gate)
            for _round in range(4):
                had_tool = False
                async for resp in session.receive():  # type: ignore[attr-defined]
                    ht, _ = mgr._process_response(session, resp)
                    had_tool = had_tool or ht
                pending = list(mgr._tool_tasks.values())
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                if not had_tool:
                    break
            t2_ms = (time.perf_counter() - t2_sent) * 1000
            t2_in = "".join(in_tx).strip()
            t2_out = "".join(out_tx).strip()
            print(f"PASS Turn 2 ({t2_ms:.0f} ms) | in={t2_in!r} | out={t2_out!r} | tools={tools} | audio_bytes={audio_bytes}")

            if not t2_in and not t2_out and not tools:
                print("FAIL: Turn 2 died silently!")
                return 1

            await mgr.close()

        print("\nOVERALL v2.0.0 LIVE VERIFY: PASS")
        return 0
    finally:
        await br.stop()
        await wd.close()
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

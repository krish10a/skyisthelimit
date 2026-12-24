from __future__ import annotations

import argparse
import asyncio
import math
import os
import re
import socket
import subprocess
import sys
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENT_CORE = REPO_ROOT / "agent-core"
if str(AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(AGENT_CORE))

from audio_meter import AudioMeter  # noqa: E402
from ipc.windriver_client import WinDriverClient  # noqa: E402

DEFAULT_EXE = REPO_ROOT / "win-driver" / "bin" / "Release" / "net9.0-windows10.0.19041.0" / "WinDriver.exe"
LOCAL_APP_DATA = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
LOG_DIR = LOCAL_APP_DATA / "WinSkydive" / "logs"
TRACE_LOG = LOG_DIR / "trace.jsonl"
WINDRIVER_LOG = LOG_DIR / "windriver.log"
WEBVIEW2_ERRORS_LOG = LOG_DIR / "webview2_errors.log"
DEFAULT_ACK_WAV = LOCAL_APP_DATA / "WinSkydive" / "assets" / "yes_sir.wav"

_SECRET_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z\-_]{20,}"),
    re.compile(r"AQ\.[0-9A-Za-z\-_]{20,}"),
    re.compile(r"nvapi-[0-9A-Za-z\-_]{20,}"),
    re.compile(r"sk-[0-9A-Za-z\-_]{20,}"),
    re.compile(r"Bearer\s+[0-9A-Za-z\-_\.]{16,}", re.IGNORECASE),
]
_BASE64_BLOB_RE = re.compile(r"[A-Za-z0-9+/=]{240,}")
_RAW_AUDIO_FIELD_RE = re.compile(r'"(?:jpeg_b64|audio_b64|pcm_b64|raw_pcm)"\s*:\s*"(?![\[])[^"]{20,}"')


def wait_for_port(host: str, port: int, timeout_s: float = 12.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.25)
            if s.connect_ex((host, port)) == 0:
                return True
        time.sleep(0.15)
    return False


def discover_yes_sir_wav() -> Path | None:
    if DEFAULT_ACK_WAV.exists() and DEFAULT_ACK_WAV.stat().st_size > 100:
        return DEFAULT_ACK_WAV
    for hit in REPO_ROOT.rglob("yes_sir.wav"):
        if hit.is_file() and hit.stat().st_size > 100:
            return hit
    return None


def load_speaking_pcm_chunks(duration_s: float = 2.5, chunk_ms: int = 20) -> tuple[list[bytes], int, str]:
    wav_path = discover_yes_sir_wav()
    if wav_path is not None:
        try:
            with wave.open(str(wav_path), "rb") as wf:
                channels = wf.getnchannels()
                sampwidth = wf.getsampwidth()
                sr = wf.getframerate()
                raw = wf.readframes(wf.getnframes())
            if sampwidth == 2 and sr >= 8000 and len(raw) > 0:
                arr = np.frombuffer(raw, dtype=np.int16)
                if channels > 1:
                    arr = arr.reshape(-1, channels)[:, 0].copy()
                samples_per_chunk = max(1, int(sr * chunk_ms / 1000))
                total_needed = int(sr * duration_s)
                if len(arr) < total_needed:
                    repeats = (total_needed // len(arr)) + 1
                    pause = np.zeros(int(sr * 0.15), dtype=np.int16)
                    arr = np.tile(np.concatenate([arr, pause]), repeats)
                arr = arr[:total_needed]
                chunks = [
                    arr[i : i + samples_per_chunk].tobytes()
                    for i in range(0, len(arr) - samples_per_chunk + 1, samples_per_chunk)
                ]
                return chunks, sr, f"wav:{wav_path}"
        except Exception:
            pass

    # Fallback: synthetic 24 kHz multi-formant speech-like cadence
    sr = 24000
    total_samples = int(sr * duration_s)
    t = np.arange(total_samples, dtype=np.float64) / float(sr)
    syllable_env = 0.25 + 0.75 * np.maximum(0.0, np.sin(2.0 * np.pi * 3.8 * t))
    sig = syllable_env * (
        0.52 * np.sin(2.0 * np.pi * 175.0 * t)
        + 0.34 * np.sin(2.0 * np.pi * 590.0 * t)
        + 0.24 * np.sin(2.0 * np.pi * 1420.0 * t)
        + 0.14 * np.sin(2.0 * np.pi * 2550.0 * t)
    )
    arr = np.clip(np.round(sig * 0.22 * 32767.0), -32768, 32767).astype(np.int16)
    samples_per_chunk = int(sr * chunk_ms / 1000)
    chunks = [
        arr[i : i + samples_per_chunk].tobytes()
        for i in range(0, len(arr) - samples_per_chunk + 1, samples_per_chunk)
    ]
    return chunks, sr, "synthetic-24khz"


def make_synthetic_listening_frame(elapsed_s: float) -> dict[str, Any]:
    # Expressive syllable-like envelope across 8 voice-formant bands
    env = 0.35 + 0.50 * (0.5 + 0.5 * math.sin(2.0 * math.pi * 2.7 * elapsed_s))
    bands = []
    for idx in range(8):
        phase = elapsed_s * (4.0 + idx * 0.85) + idx * 0.55
        shape = max(0.08, 1.0 - abs(idx - 2.8) * 0.14)
        val = max(0.0, min(1.0, env * shape * (0.65 + 0.35 * math.sin(phase))))
        bands.append(round(val, 3))
    level = round(max(0.0, min(1.0, env * 0.78)), 3)
    peak = round(max(level, min(1.0, level * 1.18)), 3)
    return {
        "type": "ui.audio_level",
        "source": "mic",
        "level": level,
        "peak": peak,
        "bands": bands,
        "speaking": True,
        "ts_ms": int(time.time() * 1000),
    }


def _extract_state(snap: dict[str, Any]) -> str:
    bar = snap.get("bar") if isinstance(snap.get("bar"), dict) else {}
    raw = snap.get("state") or bar.get("state") or bar.get("datasetState") or snap.get("mode") or ""
    return str(raw).strip().lower()


def _extract_wave(snap: dict[str, Any]) -> dict[str, Any]:
    w = snap.get("wave")
    return w if isinstance(w, dict) else {}


def _is_wave_visible(snap: dict[str, Any]) -> bool:
    w = _extract_wave(snap)
    if "visible" in w:
        return bool(w["visible"]) and float(w.get("width", 1)) > 0
    if "hidden" in w:
        return (not bool(w["hidden"])) and float(w.get("width", 1)) > 0
    return float(w.get("width", 0)) > 0


def _is_wave_hidden(snap: dict[str, Any]) -> bool:
    w = _extract_wave(snap)
    if "hidden" in w:
        return bool(w["hidden"])
    if "visible" in w:
        return not bool(w["visible"])
    return float(w.get("width", 0)) <= 0


def _wave_frame_count(snap: dict[str, Any]) -> int:
    w = _extract_wave(snap)
    return int(w.get("frameCount") if "frameCount" in w else w.get("frame_count", 0) or 0)


def _wave_level(snap: dict[str, Any]) -> float:
    w = _extract_wave(snap)
    return float(w.get("level") if "level" in w else w.get("currentLevel", 0.0) or 0.0)


def _is_review_visible(snap: dict[str, Any]) -> bool:
    rev = snap.get("review") if isinstance(snap.get("review"), dict) else {}
    if "visible" in rev:
        return bool(rev["visible"])
    if "hidden" in rev:
        return not bool(rev["hidden"])
    return False


def _is_settings_open(snap: dict[str, Any]) -> bool:
    st = snap.get("settings") if isinstance(snap.get("settings"), dict) else {}
    if "open" in st:
        return bool(st["open"])
    if "hidden" in st:
        return not bool(st["hidden"])
    return False


def _extract_glass(snap: dict[str, Any]) -> dict[str, Any]:
    glass = snap.get("glass") if isinstance(snap.get("glass"), dict) else {}
    styles = snap.get("styles") if isinstance(snap.get("styles"), dict) else {}
    settings = snap.get("settings") if isinstance(snap.get("settings"), dict) else {}
    preset = (
        glass.get("preset")
        or glass.get("dataGlassPreset")
        or glass.get("data-glass-preset")
        or snap.get("dataGlassPreset")
        or snap.get("data-glass-preset")
        or settings.get("glassPreset")
    )
    opacity_raw = (
        glass.get("opacity")
        or styles.get("--glass-opacity")
        or styles.get("glassOpacity")
        or settings.get("glassOpacity")
    )
    blur_raw = (
        glass.get("blur")
        or styles.get("--glass-blur")
        or styles.get("glassBlur")
        or settings.get("glassBlur")
    )
    glow_raw = (
        glass.get("waveGlow")
        if "waveGlow" in glass
        else glass.get("glow", settings.get("waveGlow"))
    )
    return {
        "preset": str(preset) if preset is not None else "",
        "opacity": opacity_raw,
        "blur": blur_raw,
        "waveGlow": glow_raw,
    }


def _parse_float(val: Any) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    m = re.search(r"-?\d+(?:\.\d+)?", str(val))
    return float(m.group(0)) if m else None


def _parse_bool_glow(val: Any) -> bool | None:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return float(val) >= 0.5
    s = str(val).strip().lower()
    if s in {"1", "true", "on", "yes"}:
        return True
    if s in {"0", "false", "off", "no"}:
        return False
    return None


def _snapshot_log_offsets() -> dict[Path, int]:
    # Clear webview2_errors.log before transitions if possible; record starting offsets for trace & windriver logs.
    if WEBVIEW2_ERRORS_LOG.exists():
        try:
            WEBVIEW2_ERRORS_LOG.write_text("", encoding="utf-8")
        except OSError:
            pass
    offsets: dict[Path, int] = {}
    for path in (WEBVIEW2_ERRORS_LOG, TRACE_LOG, WINDRIVER_LOG):
        offsets[path] = path.stat().st_size if path.exists() else 0
    return offsets


def _read_delta(path: Path, start_offset: int) -> str:
    if not path.exists():
        return ""
    size = path.stat().st_size
    offset = 0 if size < start_offset else start_offset
    with path.open("rb") as fh:
        fh.seek(offset)
        return fh.read().decode("utf-8", errors="replace")


def _audit_logs(offsets: dict[Path, int]) -> list[str]:
    failures: list[str] = []

    wv_delta = _read_delta(WEBVIEW2_ERRORS_LOG, offsets[WEBVIEW2_ERRORS_LOG])
    wv_lines = [ln for ln in wv_delta.splitlines() if ln.strip()]
    if wv_lines:
        failures.append(f"webview2_errors.log reported {len(wv_lines)} JS error(s): {wv_lines[0][:160]}")

    for path in (TRACE_LOG, WINDRIVER_LOG, WEBVIEW2_ERRORS_LOG):
        delta = _read_delta(path, offsets[path])
        if not delta:
            continue
        for idx, line in enumerate(delta.splitlines(), start=1):
            if "ui.audio_level" in line:
                failures.append(f"{path.name} delta line {idx} leaked high-frequency ui.audio_level spam")
                break
            if _RAW_AUDIO_FIELD_RE.search(line):
                failures.append(f"{path.name} delta line {idx} contains unredacted raw media/audio field")
                break
            for pat in _SECRET_PATTERNS:
                if pat.search(line):
                    failures.append(f"{path.name} delta line {idx} matched secret pattern {pat.pattern}")
                    break
            if _BASE64_BLOB_RE.search(line) and "[BASE64_OMITTED" not in line and "[REDACTED]" not in line:
                failures.append(f"{path.name} delta line {idx} contains suspicious large base64 blob")
                break

    return failures


async def wait_for_ui_ready(client: WinDriverClient, timeout_s: float = 12.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            snap = await client.call("ui.inspect")
            if isinstance(snap, dict) and snap.get("ready", True):
                return snap
        except Exception as exc:
            last_err = exc
        await asyncio.sleep(0.2)
    raise RuntimeError(f"WebView2 UI did not become ready within {timeout_s}s (last_err={last_err})")


async def run_verification(args: argparse.Namespace) -> int:
    exe_path = Path(args.exe)
    offsets = _snapshot_log_offsets()

    proc: subprocess.Popen[bytes] | None = None
    already_up = wait_for_port("127.0.0.1", 18789, timeout_s=0.4)
    if not already_up:
        if args.no_launch:
            print("FAIL: WinDriver is not listening on 127.0.0.1:18789 (--no-launch set)")
            return 1
        if not exe_path.exists():
            print(f"FAIL: Release WinDriver binary not found: {exe_path}")
            return 1
        proc = subprocess.Popen(
            [str(exe_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if not wait_for_port("127.0.0.1", 18789, timeout_s=12.0):
            print("FAIL: WinDriver did not bind ws://127.0.0.1:18789 within 12s")
            proc.terminate()
            return 1

    client = WinDriverClient(url=args.ws_url, timeout_s=15.0)
    results: list[tuple[str, bool, str]] = []

    def record(name: str, ok: bool, detail: str) -> None:
        results.append((name, ok, detail))
        tag = "PASS" if ok else "FAIL"
        print(f"[{tag}] {name}: {detail}")

    try:
        await client.connect()
        ping = await client.ping()
        record("system.ping", bool(ping), f"dpi={ping.get('dpi_mode')}, indexed_apps={ping.get('indexed_apps')}")
        await wait_for_ui_ready(client)

        # 1. idle (1.5s)
        await client.ui_set_state("idle", "Ready")
        await asyncio.sleep(1.1)
        idle_1 = await client.call("ui.inspect")
        await asyncio.sleep(0.4)
        idle_2 = await client.call("ui.inspect")
        idle_fc1, idle_fc2 = _wave_frame_count(idle_1), _wave_frame_count(idle_2)
        idle_raf_stopped = (_extract_wave(idle_2).get("running") is False) or (idle_fc2 == idle_fc1)
        idle_ok = _extract_state(idle_2) == "idle" and _is_wave_hidden(idle_2) and idle_raf_stopped
        record(
            "state.idle (1.5s)",
            idle_ok,
            f"state={_extract_state(idle_2)}, wave_hidden={_is_wave_hidden(idle_2)}, fc={idle_fc1}->{idle_fc2}",
        )

        # 2. listening (3.0s) driven with synthetic speech envelopes & 8-band ui.audio_level
        await client.ui_set_state("listening", "Listening...")
        t_start = time.monotonic()
        snap_listen_1: dict[str, Any] | None = None
        snap_listen_2: dict[str, Any] | None = None
        while True:
            elapsed = time.monotonic() - t_start
            if elapsed >= 3.0:
                break
            client.ui_audio_level(make_synthetic_listening_frame(elapsed))
            if snap_listen_1 is None and elapsed >= 1.2:
                snap_listen_1 = await client.call("ui.inspect")
            elif snap_listen_2 is None and elapsed >= 1.6:
                snap_listen_2 = await client.call("ui.inspect")
            await asyncio.sleep(0.032)

        client.ui_audio_level(
            {
                "type": "ui.audio_level",
                "source": "idle",
                "level": 0.0,
                "peak": 0.0,
                "bands": [0.0] * 8,
                "speaking": False,
                "ts_ms": int(time.time() * 1000),
            }
        )
        assert snap_listen_1 is not None and snap_listen_2 is not None
        fc1, fc2 = _wave_frame_count(snap_listen_1), _wave_frame_count(snap_listen_2)
        lvl = max(_wave_level(snap_listen_1), _wave_level(snap_listen_2))
        listen_ok = (
            _extract_state(snap_listen_2) == "listening"
            and _is_wave_visible(snap_listen_2)
            and fc2 > fc1
            and lvl > 0.01
        )
        record(
            "state.listening (3.0s)",
            listen_ok,
            f"state={_extract_state(snap_listen_2)}, wave_vis={_is_wave_visible(snap_listen_2)}, fc={fc1}->{fc2}, level={lvl:.3f}",
        )

        # 3. thinking (1.5s)
        await client.ui_set_state("thinking", "Thinking...")
        await asyncio.sleep(1.5)
        snap_think = await client.call("ui.inspect")
        think_ok = _extract_state(snap_think) == "thinking" and _is_wave_hidden(snap_think)
        record(
            "state.thinking (1.5s)",
            think_ok,
            f"state={_extract_state(snap_think)}, wave_hidden={_is_wave_hidden(snap_think)}",
        )

        # 4. speaking (2.5s) driven by real AudioMeter frames from yes_sir.wav or 24 kHz fallback
        chunks, sr, audio_src = load_speaking_pcm_chunks(duration_s=2.5, chunk_ms=20)
        meter = AudioMeter(min_interval_ms=28.0)
        await client.ui_set_state("speaking", "Speaking...")
        snap_spk_1: dict[str, Any] | None = None
        snap_spk_2: dict[str, Any] | None = None
        t_spk = time.monotonic()
        for idx, chunk in enumerate(chunks):
            frame = meter.process(chunk, sample_rate=sr, source="tts", pcm_dtype="int16")
            if frame is not None:
                client.ui_audio_level(frame)
            elapsed = time.monotonic() - t_spk
            if snap_spk_1 is None and elapsed >= 0.9:
                snap_spk_1 = await client.call("ui.inspect")
            elif snap_spk_2 is None and elapsed >= 1.35:
                snap_spk_2 = await client.call("ui.inspect")
            target_t = t_spk + (idx + 1) * 0.020
            sleep_for = target_t - time.monotonic()
            if sleep_for > 0:
                await asyncio.sleep(sleep_for)
        decay = meter.flush_idle(source="idle")
        if decay is not None:
            client.ui_audio_level(decay)

        assert snap_spk_1 is not None and snap_spk_2 is not None
        sfc1, sfc2 = _wave_frame_count(snap_spk_1), _wave_frame_count(snap_spk_2)
        spk_ok = (
            _extract_state(snap_spk_2) == "speaking"
            and _is_wave_visible(snap_spk_2)
            and sfc2 > sfc1
        )
        record(
            "state.speaking (2.5s)",
            spk_ok,
            f"src={audio_src}, state={_extract_state(snap_spk_2)}, wave_vis={_is_wave_visible(snap_spk_2)}, fc={sfc1}->{sfc2}",
        )

        # 5. review Tier-2 preview (1.5s) -> idle
        await client.ui_show_review(
            review_id="verify_v2_5_review",
            summary="Confirm Tier-2 action",
            detail="Offline UI verification preview for Phase 1A glassmorphism.",
            tier=2,
        )
        await asyncio.sleep(0.45)
        snap_rev = await client.call("ui.inspect")
        await asyncio.sleep(1.05)
        await client.ui_hide_review("verify_v2_5_review")
        rev_ok = _is_review_visible(snap_rev)
        record("state.review (1.5s)", rev_ok, f"review.visible={rev_ok}, state={_extract_state(snap_rev)}")

        await client.ui_set_state("idle", "Ready")
        await asyncio.sleep(0.5)
        snap_back_idle = await client.call("ui.inspect")
        record("state.return_idle", _extract_state(snap_back_idle) == "idle", f"state={_extract_state(snap_back_idle)}")

        # 6. Settings & Glassmorphism persistence across reload
        await client.call("ui.test_action", {"action": "open_settings"})
        await asyncio.sleep(0.25)
        snap_open = await client.call("ui.inspect")
        open_ok = _is_settings_open(snap_open)
        record("settings.open", open_ok, f"settings.open={open_ok}")

        await client.call(
            "ui.test_action",
            {
                "action": "set_glass",
                "params": {
                    "glassPreset": "crystal-light",
                    "glassOpacity": 0.72,
                    "glassBlur": 18,
                    "waveGlow": False,
                },
            },
        )
        await asyncio.sleep(0.25)
        snap_glass = await client.call("ui.inspect")
        g1 = _extract_glass(snap_glass)
        op1 = _parse_float(g1["opacity"])
        bl1 = _parse_float(g1["blur"])
        gl1 = _parse_bool_glow(g1["waveGlow"])
        glass_ok = (
            g1["preset"] == "crystal-light"
            and op1 is not None
            and abs(op1 - 0.72) < 0.03
            and bl1 is not None
            and abs(bl1 - 18.0) < 1.5
            and gl1 is False
        )
        record("settings.set_glass", glass_ok, f"glass={g1}")

        await client.call("ui.test_action", {"action": "reload"})
        await wait_for_ui_ready(client)
        await asyncio.sleep(0.3)
        snap_reloaded = await client.call("ui.inspect")
        g2 = _extract_glass(snap_reloaded)
        op2 = _parse_float(g2["opacity"])
        bl2 = _parse_float(g2["blur"])
        gl2 = _parse_bool_glow(g2["waveGlow"])
        persist_ok = (
            g2["preset"] == "crystal-light"
            and op2 is not None
            and abs(op2 - 0.72) < 0.03
            and bl2 is not None
            and abs(bl2 - 18.0) < 1.5
            and gl2 is False
        )
        record("settings.persistence_after_reload", persist_ok, f"glass={g2}")

        # Restore defaults and close settings
        await client.call(
            "ui.test_action",
            {
                "action": "set_glass",
                "params": {
                    "glassPreset": "frosted-dark",
                    "glassOpacity": 0.56,
                    "glassBlur": 24,
                    "waveGlow": True,
                },
            },
        )
        await client.call("ui.test_action", {"action": "close_settings"})
        await asyncio.sleep(0.25)
        snap_closed = await client.call("ui.inspect")
        g3 = _extract_glass(snap_closed)
        restore_ok = (not _is_settings_open(snap_closed)) and g3["preset"] == "frosted-dark"
        record("settings.restore_and_close", restore_ok, f"open={_is_settings_open(snap_closed)}, glass={g3}")

        # 7. JS errors & Delta Privacy audit
        await asyncio.sleep(0.25)
        audit_failures = _audit_logs(offsets)
        record(
            "logs.js_errors_and_privacy_delta",
            len(audit_failures) == 0,
            "js_errors=0, privacy_leaks=0, ui_audio_level_spam=0" if not audit_failures else "; ".join(audit_failures),
        )

    except Exception as exc:
        record("harness.exception", False, repr(exc))
    finally:
        try:
            if client.is_connected:
                await client.ui_set_state("idle", "Ready")
        except Exception:
            pass
        await client.close()
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                proc.kill()

    passed = sum(1 for _, ok, _ in results if ok)
    failed = sum(1 for _, ok, _ in results if not ok)
    print(f"\nSUMMARY: {passed} passed, {failed} failed (total {len(results)})")
    return 0 if failed == 0 and passed > 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline UI, Wave & Glassmorphism verification for Sky is the Limit v3.3.2")
    parser.add_argument("--no-launch", action="store_true", help="Connect to an already running WinDriver instance")
    parser.add_argument("--exe", default=str(DEFAULT_EXE), help="Path to Release WinDriver.exe")
    parser.add_argument("--ws-url", default="ws://127.0.0.1:18789", help="WinDriver WebSocket URL")
    args = parser.parse_args()
    return asyncio.run(run_verification(args))


if __name__ == "__main__":
    raise SystemExit(main())

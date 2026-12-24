from __future__ import annotations

import asyncio
import math
import os
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageGrab

REPO_ROOT = Path(__file__).resolve().parents[1]
AGENT_CORE = REPO_ROOT / "agent-core"
if str(AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(AGENT_CORE))

from audio_meter import AudioMeter  # noqa: E402
from ipc.windriver_client import WinDriverClient  # noqa: E402

RELEASE_EXE = REPO_ROOT / "win-driver" / "bin" / "Release" / "net9.0-windows10.0.19041.0" / "WinDriver.exe"
ASSETS_DIR = REPO_ROOT / "docs" / "assets"
DEFAULT_ACK_WAV = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "WinSkydive" / "assets" / "yes_sir.wav"


def find_pill_rect() -> tuple[int, int, int, int]:
    """Return physical (left, top, right, bottom) of WinDriver's topmost PillWindow via Win32."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    found: list[tuple[int, int, int, int]] = []

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value or ""
        if "WinDriver" in title or "Sky is the Limit" in title or "Pill" in title:
            r = wintypes.RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(r)):
                w = r.right - r.left
                h = r.bottom - r.top
                if 150 <= w <= 900 and 30 <= h <= 900:
                    found.append((r.left, r.top, r.right, r.bottom))
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    if found:
        return found[0]
    # Fallback to top-center pill location on 1920x1080
    sw = user32.GetSystemMetrics(0)
    cx = sw // 2
    return (cx - 220, 0, cx + 220, 120)


def make_gradient_bg(w: int, h: int) -> Image.Image:
    y = np.linspace(0, 1, h, dtype=np.float32)[:, None]
    x = np.linspace(0, 1, w, dtype=np.float32)[None, :]
    r = (11 + 14 * (1 - y) + 10 * x).clip(0, 255).astype(np.uint8)
    g = (15 + 18 * (1 - y) + 20 * (1 - x)).clip(0, 255).astype(np.uint8)
    b = (28 + 30 * (1 - y) + 22 * x).clip(0, 255).astype(np.uint8)
    arr = np.dstack([r, g, b])
    return Image.fromarray(arr, mode="RGB")


def grab_pill_frame(rect: tuple[int, int, int, int], pad: int = 24, canvas_size: tuple[int, int] = (520, 140)) -> Image.Image:
    l, t, r, b = rect
    crop = ImageGrab.grab(bbox=(max(0, l), max(0, t), r, b), all_screens=True).convert("RGBA")
    bg = make_gradient_bg(canvas_size[0], canvas_size[1]).convert("RGBA")
    cw, ch = crop.size
    px = (canvas_size[0] - cw) // 2
    py = (canvas_size[1] - ch) // 2
    bg.alpha_composite(crop, (max(0, px), max(0, py)))
    return bg.convert("RGB")


def make_listening_level(t_s: float) -> dict:
    env = 0.38 + 0.48 * (0.5 + 0.5 * math.sin(2.0 * math.pi * 2.8 * t_s))
    bands = [
        round(max(0.08, min(1.0, env * max(0.15, 1.0 - abs(i - 2.8) * 0.14) * (0.6 + 0.4 * math.sin(t_s * (4.2 + i * 0.8) + i)))), 3)
        for i in range(8)
    ]
    lvl = round(min(1.0, env * 0.82), 3)
    return {
        "type": "ui.audio_level",
        "source": "mic",
        "level": lvl,
        "peak": round(min(1.0, lvl * 1.15), 3),
        "bands": bands,
        "speaking": True,
        "ts_ms": int(time.time() * 1000),
    }


def save_gif(frames: list[Image.Image], path: Path, duration_ms: int = 60) -> None:
    pal_frames = [f.quantize(colors=128, method=Image.Quantize.MEDIANCUT) for f in frames]
    pal_frames[0].save(
        path,
        save_all=True,
        append_images=pal_frames[1:],
        duration=duration_ms,
        loop=0,
        optimize=True,
    )
    print(f"SAVED {path.name}: frames={len(frames)} size_kb={path.stat().st_size / 1024:.1f} dim={frames[0].size}")


async def wait_ready(wd: WinDriverClient, timeout_s: float = 12.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            await wd.connect(timeout_s=2.0)
            await wd.ping()
            return
        except Exception:
            await asyncio.sleep(0.25)
    raise RuntimeError("WinDriver failed to start")


async def main() -> int:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen([str(RELEASE_EXE)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wd = WinDriverClient(timeout_s=15.0)
    try:
        await wait_ready(wd)
        await asyncio.sleep(1.8)

        # Wait until WebView2 UI is loaded
        for _ in range(25):
            try:
                await wd.call("ui.inspect")
                break
            except Exception:
                await asyncio.sleep(0.2)

        # ---- DEMO 1: Voice Waves + Hero PNG ----
        await wd.ui_set_state("idle", "Remember, Sky is the Limit", None)
        await asyncio.sleep(0.35)
        pill_rect = find_pill_rect()
        print(f"PILL RECT: {pill_rect}")

        frames1: list[Image.Image] = []
        # Idle intro (4 frames)
        for _ in range(4):
            frames1.append(grab_pill_frame(pill_rect, canvas_size=(520, 120)))
            await asyncio.sleep(0.06)

        # Listening cyan waves (12 frames)
        await wd.ui_set_state("listening", "Listening…", "Live")
        await asyncio.sleep(0.15)
        for i in range(12):
            wd.ui_audio_level(make_listening_level(i * 0.08))
            await asyncio.sleep(0.05)
            f = grab_pill_frame(find_pill_rect(), canvas_size=(520, 120))
            frames1.append(f)
            if i == 6:
                f.save(ASSETS_DIR / "ui-hero.png", "PNG")
                print(f"SAVED ui-hero.png: dim={f.size}")

        # Speaking waves (10 frames)
        await wd.ui_set_state("speaking", "Yes, sir.", "Live")
        await asyncio.sleep(0.12)
        for i in range(10):
            lvl = make_listening_level(1.2 + i * 0.09)
            lvl["source"] = "tts"
            wd.ui_audio_level(lvl)
            await asyncio.sleep(0.05)
            frames1.append(grab_pill_frame(find_pill_rect(), canvas_size=(520, 120)))

        # Return idle (4 frames)
        await wd.ui_set_state("idle", "Remember, Sky is the Limit", None)
        await asyncio.sleep(0.2)
        for _ in range(4):
            frames1.append(grab_pill_frame(find_pill_rect(), canvas_size=(520, 120)))
            await asyncio.sleep(0.05)
        save_gif(frames1, ASSETS_DIR / "demo-1-voice-waves.gif", duration_ms=65)

        # ---- DEMO 2: Glassmorphism Theme Switching ----
        await wd.call("ui.test_action", {"action": "open_settings"})
        await asyncio.sleep(0.35)
        frames2: list[Image.Image] = []
        presets = [("frosted-dark", 0.56, 24), ("crystal-light", 0.68, 22), ("midnight-prism", 0.60, 26), ("frosted-dark", 0.56, 24)]
        for preset, op, blur in presets:
            await wd.call("ui.test_action", {"action": "set_glass", "preset": preset, "opacity": op, "blur": blur, "glow": True})
            await asyncio.sleep(0.18)
            r = find_pill_rect()
            for _ in range(6):
                frames2.append(grab_pill_frame(r, canvas_size=(520, 420)))
                await asyncio.sleep(0.05)
        await wd.call("ui.test_action", {"action": "close_settings"})
        await asyncio.sleep(0.2)
        save_gif(frames2, ASSETS_DIR / "demo-2-glass-themes.gif", duration_ms=80)

        # ---- DEMO 3: Safety Tier-2 Review Sheet ----
        frames3: list[Image.Image] = []
        await wd.ui_set_state("idle", "Remember, Sky is the Limit", None)
        await asyncio.sleep(0.2)
        for _ in range(4):
            frames3.append(grab_pill_frame(find_pill_rect(), canvas_size=(520, 220)))
            await asyncio.sleep(0.05)

        await wd.ui_show_review("rev_demo", "Run PowerShell: dotnet test", "Exact SHA-256 approval token bound to state_id", tier=2)
        await asyncio.sleep(0.28)
        r = find_pill_rect()
        for _ in range(14):
            frames3.append(grab_pill_frame(r, canvas_size=(520, 220)))
            await asyncio.sleep(0.06)

        await wd.ui_hide_review("rev_demo")
        await wd.ui_set_state("idle", "Remember, Sky is the Limit", None)
        await asyncio.sleep(0.25)
        for _ in range(4):
            frames3.append(grab_pill_frame(find_pill_rect(), canvas_size=(520, 220)))
            await asyncio.sleep(0.05)
        save_gif(frames3, ASSETS_DIR / "demo-3-safety-review.gif", duration_ms=70)
        return 0
    finally:
        await wd.close()
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

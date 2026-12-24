from __future__ import annotations

import asyncio
import ctypes
import math
import os
import subprocess
import sys
import time
import wave
from ctypes import wintypes
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageGrab

# MUST be called before any GetWindowRect / ImageGrab calls so 125%/150% Windows DPI scaling
# matches exact physical desktop pixels (eliminates clipped/shifted crops).
try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
except Exception:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

REPO_ROOT = Path(__file__).resolve().parents[1]
AGENT_CORE = REPO_ROOT / "agent-core"
if str(AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(AGENT_CORE))

from audio_meter import AudioMeter  # noqa: E402
from ipc.windriver_client import WinDriverClient  # noqa: E402

RELEASE_EXE = REPO_ROOT / "win-driver" / "bin" / "Release" / "net9.0-windows10.0.19041.0" / "WinDriver.exe"
ASSETS_DIR = REPO_ROOT / "docs" / "assets"
DEFAULT_ACK_WAV = (
    Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    / "WinSkydive"
    / "assets"
    / "yes_sir.wav"
)


def find_pill_rect_for_pid(target_pid: int) -> tuple[int, int, int, int]:
    """Find the exact physical virtual-screen bounds of the WinDriver pill window owned by target_pid."""
    user32 = ctypes.windll.user32
    candidates: list[tuple[int, int, int, int]] = []

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value != target_pid:
            return True
        r = wintypes.RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(r)):
            w = r.right - r.left
            h = r.bottom - r.top
            # Exclude full-screen OverlayWindow (width >= 1000) and tiny 0x0 helper windows
            if 160 <= w <= 950 and 30 <= h <= 1200:
                candidates.append((r.left, r.top, r.right, r.bottom))
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    if not candidates:
        raise RuntimeError(f"Could not locate visible PillWindow for WinDriver PID {target_pid}")
    # Prefer the largest matching non-overlay window
    candidates.sort(key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True)
    return candidates[0]


def make_studio_backdrop(w: int, h: int, accent_rgb: tuple[int, int, int] = (34, 211, 238)) -> Image.Image:
    """Clean, minimal graphite studio backdrop with a subtle top-center ambient glow."""
    y = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    x = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]

    # Base deep graphite gradient (#090C12 -> #0F141E)
    r = np.full((h, w), 10.0, dtype=np.float32) + 6.0 * y
    g = np.full((h, w), 13.0, dtype=np.float32) + 7.0 * y
    b = np.full((h, w), 20.0, dtype=np.float32) + 10.0 * y

    # Subtle radial glow behind center pill
    dx = (x - 0.5) * 1.9
    dy = (y - 0.45) * 2.2
    glow = np.exp(-(dx * dx + dy * dy) * 2.4) * 0.16

    r = np.clip(r + glow * accent_rgb[0], 0, 255).astype(np.uint8)
    g = np.clip(g + glow * accent_rgb[1], 0, 255).astype(np.uint8)
    b = np.clip(b + glow * accent_rgb[2], 0, 255).astype(np.uint8)
    return Image.fromarray(np.dstack([r, g, b]), mode="RGB")


def composite_pill(
    crop: Image.Image,
    canvas_size: tuple[int, int],
    *,
    accent_rgb: tuple[int, int, int] = (34, 211, 238),
    caption: str | None = None,
) -> Image.Image:
    cw_max, ch_max = canvas_size[0] - 80, canvas_size[1] - (88 if caption else 56)
    src = crop.convert("RGBA")
    # Preserve crisp aspect ratio; upscale gently if tiny on 1080p for high-DPI readability
    scale = min(cw_max / max(1, src.width), ch_max / max(1, src.height))
    scale = min(scale, 1.35)
    nw = max(1, int(round(src.width * scale)))
    nh = max(1, int(round(src.height * scale)))
    if (nw, nh) != src.size:
        src = src.resize((nw, nh), Image.Resampling.LANCZOS)

    bg = make_studio_backdrop(canvas_size[0], canvas_size[1], accent_rgb=accent_rgb).convert("RGBA")
    px = (canvas_size[0] - nw) // 2
    py = (canvas_size[1] - nh) // 2 - (10 if caption else 0)

    # Subtle outer drop shadow for card separation
    shadow = Image.new("RGBA", canvas_size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.rounded_rectangle((px - 2, py + 8, px + nw + 2, py + nh + 12), radius=18, fill=(0, 0, 0, 110))
    shadow = shadow.filter(ImageFilter.GaussianBlur(14))
    bg.alpha_composite(shadow)

    # Clean rounded mask on crop edges so no stray desktop fringe appears
    mask = Image.new("L", (nw, nh), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle((0, 0, nw - 1, nh - 1), radius=min(21, nh // 2), fill=255)
    bg.paste(src, (px, py), mask)

    # Delicate 1px hairline border frame on outer studio canvas
    draw = ImageDraw.Draw(bg)
    draw.rounded_rectangle((1, 1, canvas_size[0] - 2, canvas_size[1] - 2), radius=14, outline=(255, 255, 255, 22), width=1)

    if caption:
        try:
            font = ImageFont.truetype("seguivsb.ttf", 14)
        except Exception:
            try:
                font = ImageFont.truetype("segoeui.ttf", 14)
            except Exception:
                font = ImageFont.load_default()
        bbox = draw.textbbox((0, 0), caption, font=font)
        tw = bbox[2] - bbox[0]
        draw.text(((canvas_size[0] - tw) // 2, canvas_size[1] - 32), caption, fill=(148, 163, 184, 230), font=font)

    return bg.convert("RGB")


def grab_window_exact(pid: int) -> tuple[Image.Image, tuple[int, int, int, int]]:
    last_err: Exception | None = None
    for _ in range(10):
        try:
            rect = find_pill_rect_for_pid(pid)
            l, t, r, b = rect
            crop = ImageGrab.grab(bbox=(l, t, r, b), all_screens=True)
            return crop, rect
        except Exception as exc:
            last_err = exc
            time.sleep(0.08)
    raise RuntimeError(f"grab_window_exact failed: {last_err}")


def make_audio_frame(t_s: float, source: str = "mic", boost: float = 0.85) -> dict:
    env = 0.35 + 0.55 * (0.5 + 0.5 * math.sin(2.0 * math.pi * 2.4 * t_s))
    bands = [
        round(
            max(
                0.08,
                min(
                    1.0,
                    env
                    * max(0.18, 1.0 - abs(i - 2.6) * 0.14)
                    * (0.60 + 0.40 * math.sin(t_s * (4.0 + i * 0.85) + i * 0.5)),
                ),
            ),
            3,
        )
        for i in range(8)
    ]
    lvl = round(min(1.0, env * boost), 3)
    return {
        "type": "ui.audio_level",
        "source": source,
        "level": lvl,
        "peak": round(min(1.0, lvl * 1.15), 3),
        "bands": bands,
        "speaking": True,
        "ts_ms": int(time.time() * 1000),
    }


def load_ack_levels(max_frames: int = 16) -> list[dict]:
    """Compute real AudioMeter frames from cached yes_sir.wav if present, else synthetic 24 kHz fallback."""
    if not DEFAULT_ACK_WAV.exists():
        return [make_audio_frame(i * 0.08, source="tts", boost=0.82) for i in range(max_frames)]
    try:
        with wave.open(str(DEFAULT_ACK_WAV), "rb") as wf:
            sr = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
        arr = np.frombuffer(raw, dtype=np.int16)
        chunk = max(1, int(sr * 0.04))
        meter = AudioMeter(min_interval_ms=0)
        frames: list[dict] = []
        for i in range(0, len(arr) - chunk + 1, chunk):
            f = meter.process_pcm(arr[i : i + chunk], sample_rate=sr, source="tts")
            if f is not None and f.get("level", 0) > 0.04:
                frames.append(f)
        if len(frames) >= 6:
            return frames[:max_frames]
    except Exception:
        pass
    return [make_audio_frame(i * 0.08, source="tts", boost=0.82) for i in range(max_frames)]


def save_gif(frames: list[Image.Image], path: Path, duration_ms: int = 75) -> None:
    pal_frames = [f.quantize(colors=160, method=Image.Quantize.MEDIANCUT) for f in frames]
    pal_frames[0].save(
        path,
        save_all=True,
        append_images=pal_frames[1:],
        duration=duration_ms,
        loop=0,
        optimize=True,
    )
    print(f"SAVED {path.name}: frames={len(frames)} size_kb={path.stat().st_size / 1024:.1f} dim={frames[0].size}")


def build_social_preview(logo_path: Path, hero_crop: Image.Image, out_path: Path) -> None:
    """Create a crisp 1280x640 GitHub social-preview.png using the real logo + authentic pill capture."""
    W, H = 1280, 640
    bg = make_studio_backdrop(W, H, accent_rgb=(34, 211, 238)).convert("RGBA")
    draw = ImageDraw.Draw(bg)

    # Subtle grid dots (alpha-composited softly so text stays razor-sharp)
    dots = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    dd = ImageDraw.Draw(dots)
    for gx in range(48, W, 48):
        for gy in range(48, H, 48):
            if 90 <= gx <= 1180 and 110 <= gy <= 360:
                continue
            dd.ellipse((gx - 1, gy - 1, gx + 1, gy + 1), fill=(255, 255, 255, 18))
    bg.alpha_composite(dots)

    # Logo
    logo = Image.open(logo_path).convert("RGBA").resize((112, 112), Image.Resampling.LANCZOS)
    bg.alpha_composite(logo, (88, 128))

    try:
        f_title = ImageFont.truetype("segoeuib.ttf", 64)
        f_tag = ImageFont.truetype("seguisb.ttf", 28)
        f_sub = ImageFont.truetype("segoeui.ttf", 21)
        f_chip = ImageFont.truetype("consola.ttf", 16)
    except Exception:
        f_title = f_tag = f_sub = f_chip = ImageFont.load_default()

    draw.text((226, 130), "Sky is the Limit", fill=(248, 250, 252, 255), font=f_title)
    draw.text((228, 206), "Remember, Sky is the Limit.", fill=(56, 189, 248, 255), font=f_tag)
    draw.text(
        (88, 276),
        "Native Windows 11 voice-and-vision AI desktop copilot.\n"
        "COM UIA3 · Borderless Capture · Persistent Async PowerShell · 5-Control Safety",
        fill=(148, 163, 184, 240),
        font=f_sub,
        spacing=10,
    )

    # Authentic pill showcase inside lower-center frame
    pill = hero_crop.convert("RGBA")
    pw = min(980, pill.width * 2)
    scale = pw / max(1, pill.width)
    ph = int(round(pill.height * scale))
    if ph > 140:
        scale = 140 / max(1, pill.height)
        pw = int(round(pill.width * scale))
        ph = 140
    pill = pill.resize((pw, ph), Image.Resampling.LANCZOS)
    px = (W - pw) // 2
    py = 408

    mask = Image.new("L", (pw, ph), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, pw - 1, ph - 1), radius=min(28, ph // 2), fill=255)
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle((px - 4, py + 10, px + pw + 4, py + ph + 16), radius=30, fill=(0, 0, 0, 140))
    shadow = shadow.filter(ImageFilter.GaussianBlur(18))
    bg.alpha_composite(shadow)
    bg.paste(pill, (px, py), mask)

    # Bottom technical metadata strip
    meta = "github.com/krish10a/skyisthelimit   ·   .NET 9 WinExe   ·   Python 3.14   ·   Apache-2.0"
    mb = draw.textbbox((0, 0), meta, font=f_chip)
    draw.text(((W - (mb[2] - mb[0])) // 2, 580), meta, fill=(100, 116, 139, 240), font=f_chip)

    draw.rounded_rectangle((1, 1, W - 2, H - 2), radius=18, outline=(255, 255, 255, 24), width=1)
    bg.convert("RGB").save(out_path, "PNG", optimize=True)
    print(f"SAVED {out_path.name}: dim={bg.size} size_kb={out_path.stat().st_size / 1024:.1f}")


async def wait_ready(wd: WinDriverClient, timeout_s: float = 12.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            await wd.connect(timeout_s=2.0)
            await wd.ping()
            return
        except Exception:
            await asyncio.sleep(0.2)
    raise RuntimeError("WinDriver failed to start")


def _start_clean_backdrop_process() -> subprocess.Popen:
    """Spawn a borderless graphite studio window directly behind the pill so translucent glass stays pure."""
    code = (
        "import tkinter as tk;"
        "r=tk.Tk();r.overrideredirect(True);"
        "r.geometry(f'{r.winfo_screenwidth()}x{r.winfo_screenheight()}+0+0');"
        "r.configure(bg='#0b101a');"
        "r.attributes('-topmost', True);"
        "r.after(30000, r.destroy);"
        "r.mainloop()"
    )
    return subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


async def main() -> int:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    bg_proc = _start_clean_backdrop_process()
    await asyncio.sleep(0.35)
    proc = subprocess.Popen([str(RELEASE_EXE)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wd = WinDriverClient(timeout_s=15.0)
    try:
        await wait_ready(wd)
        for _ in range(30):
            try:
                await wd.call("ui.inspect")
                break
            except Exception:
                await asyncio.sleep(0.2)
        await asyncio.sleep(0.5)

        # ---- DEMO 1: Voice Waves + Hero PNG + Social Preview ----
        await wd.ui_set_state("idle", "Remember, Sky is the Limit", None)
        await asyncio.sleep(0.4)
        crop0, rect0 = grab_window_exact(proc.pid)
        print(f"EXACT PHYSICAL PILL RECT (idle): {rect0} size={crop0.size}")

        frames1: list[Image.Image] = []
        for _ in range(4):
            c, _ = grab_window_exact(proc.pid)
            frames1.append(composite_pill(c, (880, 220), accent_rgb=(56, 189, 248), caption="Idle · Ready"))
            await asyncio.sleep(0.06)

        await wd.ui_set_state("listening", "Listening…", "Live")
        await asyncio.sleep(0.2)
        hero_crop = crop0
        for i in range(12):
            wd.ui_audio_level(make_audio_frame(i * 0.11, source="mic", boost=0.88))
            await asyncio.sleep(0.055)
            c, _ = grab_window_exact(proc.pid)
            if i == 5:
                hero_crop = c
                hero_img = composite_pill(c, (960, 240), accent_rgb=(34, 211, 238), caption="Listening · Real-Time 60 FPS Audio-Reactive Waveform")
                hero_img.save(ASSETS_DIR / "ui-hero.png", "PNG", optimize=True)
                hero_img.save(ASSETS_DIR / "demo-1-poster.png", "PNG", optimize=True)
                print(f"SAVED ui-hero.png & demo-1-poster.png: dim={hero_img.size}")
            frames1.append(composite_pill(c, (880, 220), accent_rgb=(34, 211, 238), caption="Listening · Real-Time Waveform"))

        await wd.ui_set_state("speaking", "Yes, sir.", "Live")
        await asyncio.sleep(0.18)
        tts_levels = load_ack_levels(12)
        for lvl in tts_levels:
            wd.ui_audio_level(lvl)
            await asyncio.sleep(0.055)
            c, _ = grab_window_exact(proc.pid)
            frames1.append(composite_pill(c, (880, 220), accent_rgb=(129, 140, 248), caption="Speaking · Cached Wake Ack (yes_sir.wav)"))

        await wd.ui_set_state("idle", "Remember, Sky is the Limit", None)
        await asyncio.sleep(0.25)
        for _ in range(4):
            c, _ = grab_window_exact(proc.pid)
            frames1.append(composite_pill(c, (880, 220), accent_rgb=(56, 189, 248), caption="Idle · Ready"))
            await asyncio.sleep(0.06)

        save_gif(frames1, ASSETS_DIR / "demo-1-voice-waves.gif", duration_ms=70)
        build_social_preview(ASSETS_DIR / "logo.png", hero_crop, ASSETS_DIR / "social-preview.png")

        # ---- DEMO 2: Glassmorphism Themes ----
        await wd.call("ui.test_action", {"action": "open_settings"})
        await asyncio.sleep(0.45)
        frames2: list[Image.Image] = []
        presets = [
            ("frosted-dark", 0.56, 24, (34, 211, 238), "Theme · Frosted Dark"),
            ("crystal-light", 0.72, 22, (56, 189, 248), "Theme · Crystal Light"),
            ("midnight-prism", 0.62, 26, (167, 139, 250), "Theme · Midnight Prism"),
            ("frosted-dark", 0.56, 24, (34, 211, 238), "Theme · Frosted Dark"),
        ]
        for idx, (preset, op, blur, rgb, cap) in enumerate(presets):
            await wd.call("ui.test_action", {"action": "set_glass", "preset": preset, "opacity": op, "blur": blur, "glow": True})
            await asyncio.sleep(0.25)
            c, _ = grab_window_exact(proc.pid)
            comp = composite_pill(c, (880, 620), accent_rgb=rgb, caption=cap)
            if idx == 0:
                comp.save(ASSETS_DIR / "demo-2-poster.png", "PNG", optimize=True)
                print(f"SAVED demo-2-poster.png: dim={comp.size}")
            for _ in range(7):
                frames2.append(comp)
        await wd.call("ui.test_action", {"action": "close_settings"})
        await asyncio.sleep(0.25)
        save_gif(frames2, ASSETS_DIR / "demo-2-glass-themes.gif", duration_ms=110)

        # ---- DEMO 3: Safety Tier-2 Review Sheet ----
        frames3: list[Image.Image] = []
        await wd.ui_set_state("idle", "Remember, Sky is the Limit", None)
        await asyncio.sleep(0.25)
        c, _ = grab_window_exact(proc.pid)
        idle_comp = composite_pill(c, (880, 340), accent_rgb=(56, 189, 248), caption="Idle · Protected")
        for _ in range(5):
            frames3.append(idle_comp)

        await wd.ui_show_review(
            "rev_demo",
            "Run PowerShell: dotnet test",
            "SHA-256 approval token bound to exact tool args + live state_id",
            tier=2,
        )
        await asyncio.sleep(0.35)
        c, _ = grab_window_exact(proc.pid)
        rev_comp = composite_pill(c, (880, 340), accent_rgb=(251, 191, 36), caption="Tier-2 Approval Preview · Exact-Call Token Required")
        rev_comp.save(ASSETS_DIR / "demo-3-poster.png", "PNG", optimize=True)
        print(f"SAVED demo-3-poster.png: dim={rev_comp.size}")
        for _ in range(16):
            frames3.append(rev_comp)

        await wd.ui_hide_review("rev_demo")
        await wd.ui_set_state("idle", "Remember, Sky is the Limit", None)
        await asyncio.sleep(0.25)
        c, _ = grab_window_exact(proc.pid)
        done_comp = composite_pill(c, (880, 340), accent_rgb=(56, 189, 248), caption="Returned to Idle")
        for _ in range(5):
            frames3.append(done_comp)
        save_gif(frames3, ASSETS_DIR / "demo-3-safety-review.gif", duration_ms=90)
        return 0
    finally:
        await wd.close()
        proc.terminate()
        bg_proc.terminate()
        try:
            proc.wait(timeout=4)
        except Exception:
            proc.kill()
        try:
            bg_proc.wait(timeout=2)
        except Exception:
            bg_proc.kill()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

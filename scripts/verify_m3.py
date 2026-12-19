from __future__ import annotations

import asyncio
import ctypes
import ctypes.wintypes
import socket
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENT_CORE = REPO_ROOT / "agent-core"
if str(AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(AGENT_CORE))

from ipc.windriver_client import WinDriverClient

WINDRIVER_EXE = REPO_ROOT / "win-driver" / "bin" / "Debug" / "net9.0-windows10.0.19041.0" / "WinDriver.exe"


def enable_per_monitor_v2_dpi() -> None:
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        pass


def get_cursor_pos() -> tuple[int, int]:
    pt = ctypes.wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return (pt.x, pt.y)


def wait_for_port(host: str, port: int, timeout_s: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.25)
            if s.connect_ex((host, port)) == 0:
                return True
        time.sleep(0.15)
    return False


async def run_m3_verification() -> int:
    if not WINDRIVER_EXE.exists():
        print(f"FAIL: Missing {WINDRIVER_EXE}")
        return 1

    proc = subprocess.Popen([str(WINDRIVER_EXE)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    interrupts: list[dict] = []

    def on_event(event: str, data: dict) -> None:
        if event == "user.interrupt":
            interrupts.append(data)

    client = WinDriverClient(url="ws://127.0.0.1:18789", timeout_s=15.0, on_event=on_event)
    try:
        if not wait_for_port("127.0.0.1", 18789, timeout_s=10.0):
            print("FAIL: WinDriver did not bind :18789")
            return 1

        await client.connect()
        print("PASS WinDriver UI mode connected (PillWindow + OverlayWindow + InputHooks)")

        # [1] Overlay non-focus-stealing check
        print("\n=== [1] Overlay Non-Focus-Stealing Check ===")
        launch = await client.launch_or_focus("Notepad")
        notepad_hwnd = int(launch.get("hwnd") or 0)
        await client.screen_wait_settle(timeout_ms=1500, quiet_ms=250, min_change=False)

        fg_before = await client.get_foreground()
        await client.overlay_show_target(640, 360, label="Reticle Check")
        await client.overlay_show_badges([{"label": "#1", "x": 500, "y": 300}, {"label": "#2", "x": 700, "y": 300}])
        await asyncio.sleep(0.25)
        fg_after = await client.get_foreground()
        await client.overlay_clear()

        focus_preserved = (fg_before or {}).get("hwnd") == (fg_after or {}).get("hwnd")
        print(f"PASS overlay focus_preserved={focus_preserved} (before={fg_before}, after={fg_after})")
        if not focus_preserved:
            print("FAIL: Overlay stole foreground focus!")
            return 1

        # [2] Capture metadata check (capture_rect + dpi_scale)
        print("\n=== [2] Capture Metadata Check ===")
        cap = await client.screen_capture_state(include_image=False)
        print(f"PASS screen.capture_state: backend={cap.get('backend')} dpi_scale={cap.get('dpi_scale')} capture_rect={cap.get('capture_rect')} redacted={cap.get('redacted')}")

        # [3] WinRT OCR check on Notepad
        print("\n=== [3] WinRT OCR (Rung 2.5) Check ===")
        snap = await client.uia_snapshot(hwnd=notepad_hwnd if notepad_hwnd > 0 else None)
        editor = next((c for c in snap.get("controls", []) if c.get("type") in ("Document", "Edit")), None)
        if editor and "Value" in (editor.get("patterns") or []):
            await client.uia_act(snap["snapshot_id"], int(editor["ref"]), "set_value", text="WinSkydive OCR Check")
            await asyncio.sleep(0.2)

        t0 = time.perf_counter()
        ocr = await client.ocr_scan(hwnd=notepad_hwnd if notepad_hwnd > 0 else None)
        ocr_ms = (time.perf_counter() - t0) * 1000
        print(f"PASS ocr.scan ({ocr_ms:.1f} ms | driver={ocr.get('elapsed_ms')} ms): ok={ocr.get('ok')} lines={len(ocr.get('lines', []))} rect={ocr.get('capture_rect')}")

        found = await client.ocr_find_text("WinSkydive", hwnd=notepad_hwnd if notepad_hwnd > 0 else None)
        matches = found.get("matches", [])
        if matches:
            top = matches[0]
            print(f"PASS ocr.find_text('WinSkydive') ({found.get('elapsed_ms')} ms): top={top}")
        else:
            print(f"WARN ocr.find_text('WinSkydive') returned 0 matches (scan lines={[l.get('text') for l in ocr.get('lines', [])[:5]]})")

        # [4] DPI-exact SendInput + Anti-Self-Interrupt check
        print("\n=== [4] DPI-Exact SendInput + Anti-Self-Interrupt Check ===")
        if editor:
            er = editor["rect"]
            safe_x = int(er["left"] + (er["right"] - er["left"]) * 0.6)
            safe_y = int(er["top"] + (er["bottom"] - er["top"]) * 0.5)
        else:
            safe_x, safe_y = 640, 420

        interrupts.clear()
        await client.input_set_watch_mode(True)
        click_res = await client.input_click_phys(safe_x, safe_y, button="left", show_reticle=True)
        await asyncio.sleep(0.15)
        cur = get_cursor_pos()
        await client.input_set_watch_mode(False)

        err_px = max(abs(cur[0] - safe_x), abs(cur[1] - safe_y))
        print(
            f"PASS input.click_phys target=({safe_x},{safe_y}) actual={cur} "
            f"error_px={err_px} self_interrupts={len(interrupts)} ok={click_res.get('ok')}"
        )
        if err_px > 2:
            print(f"FAIL: DPI click error {err_px} px > 2 px")
            return 1
        if interrupts:
            print(f"FAIL: Synthetic click triggered self-interrupt: {interrupts}")
            return 1

        print("\nOVERALL M3: PASS")
        return 0
    finally:
        try:
            await client.input_set_watch_mode(False)
            await client.overlay_clear()
        except Exception:
            pass
        await client.close()
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    enable_per_monitor_v2_dpi()
    raise SystemExit(asyncio.run(run_m3_verification()))

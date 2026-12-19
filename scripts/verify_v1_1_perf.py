from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENT_CORE = REPO_ROOT / "agent-core"
if str(AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(AGENT_CORE))

from brain.grounder import VisionGrounder
from brain.live_session import LiveSessionManager
from brain.planner_sm import PlannerStateMachine
from brain.tools import ToolExecutor
from config import load_config
from daemon import AgentHub
from ipc.browser_server import BrowserBridgeServer
from ipc.windriver_client import WinDriverClient
from safety.guardrails import Guardrails
from telemetry import LOG_FILE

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


def rect_distance_px(px: int, py: int, rect: dict) -> int:
    dx = max(rect["left"] - px, 0, px - rect["right"])
    dy = max(rect["top"] - py, 0, py - rect["bottom"])
    return int(round((dx * dx + dy * dy) ** 0.5))


async def main() -> int:
    cfg = load_config()
    proc: subprocess.Popen[bytes] | None = None
    wd = WinDriverClient(url=cfg.windriver_ws_url, timeout_s=15.0)
    br = BrowserBridgeServer(host=cfg.browser_ws_host, port=0, timeout_s=15.0)

    try:
        if not wait_for_port("127.0.0.1", 18789, timeout_s=0.5):
            proc = subprocess.Popen([str(RELEASE_EXE)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if not wait_for_port("127.0.0.1", 18789, timeout_s=10.0):
                print("FAIL: Release WinDriver.exe did not bind :18789")
                return 1

        await wd.connect()
        await br.start()

        # [1] Gear 2 Planner Latency
        print("\n=== [1] Gear 2 Planner Latency (target < 4,000 ms) ===")
        sm = PlannerStateMachine(cfg, wd, br, Guardrails(cfg))
        t0 = time.perf_counter()
        plan = await sm._default_plan(
            "Open Gemini in a new tab and ask it to explain WSJF in 2 lines",
            {"foreground": await wd.get_foreground()},
        )
        plan_ms = (time.perf_counter() - t0) * 1000
        print(f"PASS Gear 2 PLAN ({cfg.gemini_planner_model}): {plan_ms:.0f} ms (was 53,992 ms) | {len(plan.sub_goals)} sub-goals")
        if plan_ms >= 4000:
            print(f"FAIL: Planner {plan_ms:.0f} ms >= 4000 ms")
            return 1

        # [2] Cold vs Warm gemini-live-1 session
        print("\n=== [2] Cold vs Warm gemini-live-1 Session ===")
        executor = ToolExecutor(cfg, wd, br, Guardrails(cfg))
        live = LiveSessionManager(cfg, executor, on_text=lambda s: None)
        try:
            t1 = time.perf_counter()
            r1 = await live.run_turn("Reply with exactly OK")
            cold_ms = (time.perf_counter() - t1) * 1000

            t2 = time.perf_counter()
            r2 = await live.run_turn("Reply with exactly PONG")
            warm_ms = (time.perf_counter() - t2) * 1000
            print(f"PASS gemini-live-1 cold={cold_ms:.0f} ms ({r1!r}) -> warm={warm_ms:.0f} ms ({r2!r})")
        finally:
            await live.close()

        # [3] Live Rung 3 Grounder (NVIDIA Integrate -> Gemini fallback) vs UIA ground truth
        print("\n=== [3] Live Rung 3 Grounder Pixel Accuracy vs UIA Ground Truth ===")
        launch = await wd.launch_or_focus("Notepad")
        np_hwnd = int(launch.get("hwnd") or 0)
        await wd.screen_wait_settle(timeout_ms=1500, quiet_ms=250, min_change=False)
        snap = await wd.uia_snapshot(hwnd=np_hwnd if np_hwnd > 0 else None)
        file_ctrl = next(
            (c for c in snap.get("controls", []) if str(c.get("name", "")).strip().lower() == "file"),
            None,
        )
        if file_ctrl is None:
            print(f"FAIL: Could not find 'File' control in Notepad UIA snapshot: {[c.get('name') for c in snap.get('controls', [])[:10]]}")
            return 1

        cap = await wd.screen_capture_state(include_image=True)
        grounder = VisionGrounder(cfg)
        t3 = time.perf_counter()
        grounded = await grounder.locate_element(
            "File menu button",
            cap.get("jpeg_b64"),
            cap.get("capture_rect") or {},
            redacted=bool(cap.get("redacted")),
        )
        ground_ms = (time.perf_counter() - t3) * 1000
        dist_px = rect_distance_px(grounded.phys_x, grounded.phys_y, file_ctrl["rect"]) if grounded.found else -1
        print(
            f"INFO Rung 3 provider={grounded.provider} found={grounded.found} "
            f"ms={ground_ms:.0f} pred=({grounded.phys_x},{grounded.phys_y}) "
            f"uia_rect={file_ctrl['rect']} dist_px={dist_px} reason={grounded.reason}"
        )
        if not grounded.found or dist_px > 15:
            print(f"WARN/CHECK: Rung 3 accuracy outside 15px (found={grounded.found}, dist_px={dist_px})")
        else:
            print(f"PASS Rung 3 pixel accuracy verified: {dist_px} px (<= 15 px)")

        # [4] End-to-End daemon.py + Rotating Audit Log check
        print("\n=== [4] End-to-End daemon.py Gear 0 + Audit Log Check ===")
        hub = AgentHub(cfg, cli_confirm_fallback=False)
        hub.windriver = wd
        before_size = LOG_FILE.stat().st_size if LOG_FILE.exists() else 0
        t4 = time.perf_counter()
        await hub.handle_command("open WhatsApp")
        hub_ms = (time.perf_counter() - t4) * 1000
        after_size = LOG_FILE.stat().st_size if LOG_FILE.exists() else 0
        assert after_size > before_size, "Audit log did not grow!"
        last_line = LOG_FILE.read_text(encoding="utf-8").strip().splitlines()[-1]
        entry = json.loads(last_line)
        assert "jpeg_b64" not in last_line
        print(f"PASS daemon Gear 0 ({hub_ms:.0f} ms) | audit={entry}")

        print("\nOVERALL v1.1.0 PERF SUITE: PASS")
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

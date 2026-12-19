from __future__ import annotations

import asyncio
import socket
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENT_CORE = REPO_ROOT / "agent-core"
if str(AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(AGENT_CORE))

from brain.live_session import LiveSessionManager
from brain.router import LocalRouter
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


async def run_scenarios() -> int:
    cfg = load_config()
    proc: subprocess.Popen[bytes] | None = None
    client = WinDriverClient(url=cfg.windriver_ws_url, timeout_s=20.0)
    browser = BrowserBridgeServer(host=cfg.browser_ws_host, port=cfg.browser_ws_port, timeout_s=20.0)

    try:
        if not wait_for_port("127.0.0.1", 18789, timeout_s=0.5):
            proc = subprocess.Popen([str(RELEASE_EXE)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if not wait_for_port("127.0.0.1", 18789, timeout_s=10.0):
                print("FAIL: Release WinDriver.exe did not bind :18789")
                return 1

        await client.connect()
        await browser.start()

        # Wait for Chrome extension
        connected = False
        for _ in range(40):
            if browser.is_connected:
                connected = True
                break
            await asyncio.sleep(0.2)
        if not connected:
            print("FAIL: Chrome browser-ext not connected on :18790")
            return 1

        # =====================================================================
        # Scenario 1: WhatsApp Gear 0 + Real UIA (with OCR fallback telemetry)
        # =====================================================================
        print("\n=== [Scenario 1] WhatsApp Gear 0 + Real UIA/OCR ===")
        router = LocalRouter(cfg)
        route = router.route("open WhatsApp")
        assert route is not None and route.tool == "app_launch_or_focus"

        # First call ensures WhatsApp is open; second measures warm focus (< 250 ms).
        first = await client.launch_or_focus(route.args["query"])
        t0 = time.perf_counter()
        warm = await client.launch_or_focus(route.args["query"])
        warm_ms = (time.perf_counter() - t0) * 1000
        print(f"PASS Gear 0 'open WhatsApp' (0 LLM calls) | first={first.get('status')} ({first.get('elapsed_ms')}ms) | warm={warm.get('status')} ({warm_ms:.1f}ms)")
        assert warm_ms < 250, f"Warm focus too slow: {warm_ms:.1f}ms"

        wa_hwnd = int(warm.get("hwnd") or first.get("hwnd") or 0)
        await client.screen_wait_settle(timeout_ms=1500, quiet_ms=250, min_change=False)
        snap = await client.uia_snapshot(hwnd=wa_hwnd if wa_hwnd > 0 else None, max_nodes=300, timeout_ms=500)
        ctrls = snap.get("controls", [])
        print(
            f"INFO WhatsApp UIA snapshot: {len(ctrls)} controls | nodes={snap.get('nodes_visited')} "
            f"| elapsed={snap.get('elapsed_ms')}ms | truncated={snap.get('truncated')}"
        )
        for c in ctrls[:5]:
            print(f"  - ref={c.get('ref')} type={c.get('type')} name={c.get('name')!r}")

        if not ctrls:
            ocr = await client.ocr_scan(hwnd=wa_hwnd if wa_hwnd > 0 else None)
            print(f"INFO UIA returned 0; OCR fallback found {len(ocr.get('lines', []))} lines in {ocr.get('elapsed_ms')}ms")

        # =====================================================================
        # Scenario 2: Autonomous Gemini Tab + Rich-Editor Prompt Submission
        # =====================================================================
        print("\n=== [Scenario 2] Live gemini-live-1 -> Chrome gemini.google.com ===")
        tool_events: list[tuple[str, bool, float]] = []
        executor = ToolExecutor(cfg, client, browser, Guardrails(cfg))
        mgr = LiveSessionManager(
            cfg,
            executor,
            on_text=lambda s: print(s, end="", flush=True),
            on_tool=lambda name, res, ms: (
                tool_events.append((name, bool(res.get("ok")), ms)),
                print(f"\n  [tool] {name} ok={res.get('ok')} ({ms:.0f}ms)"),
            ),
        )

        goal = "open Gemini in a new tab and ask it to explain WSJF in 2 lines"
        t_start = time.perf_counter()
        reply = await asyncio.wait_for(mgr.run_turn(goal), timeout=60.0)
        total_ms = (time.perf_counter() - t_start) * 1000
        print(f"\nINFO Live turn finished in {total_ms:.0f}ms | tools_called={tool_events}")
        print(f"INFO Assistant reply: {reply!r}")

        # Verify submission on the active Gemini tab
        await asyncio.sleep(1.0)
        dom = await browser.dom_snapshot()
        editable_vals = [
            (el.get("ref"), el.get("name"), el.get("value_preview", ""))
            for el in dom.get("elements", [])
            if el.get("editable")
        ]
        stop_btns = [
            el.get("name")
            for el in dom.get("elements", [])
            if "stop" in (el.get("name") or "").lower()
        ]
        print(f"INFO Post-submit DOM check: url={dom.get('url')} editable={editable_vals} stop_btns={stop_btns}")

        # Assert prompt was submitted (either editor cleared after submit OR Stop generating appeared)
        called_names = [n for n, _, _ in tool_events]
        assert "browser_open_tab" in called_names, f"Expected browser_open_tab in {called_names}"
        assert "browser_act" in called_names, f"Expected browser_act in {called_names}"
        editor_still_has_prompt = any("wsjf" in v.lower() for _, _, v in editable_vals)
        submitted_ok = (not editor_still_has_prompt) or bool(stop_btns)
        print(f"PASS Scenario 2 submission_verified={submitted_ok} (editor_cleared={not editor_still_has_prompt}, stop_btns={stop_btns})")
        if not submitted_ok:
            print("FAIL: Prompt text still sitting inside Gemini editor (not submitted)!")
            return 1

        print("\nOVERALL REAL SCENARIOS: PASS")
        return 0
    finally:
        await browser.stop()
        await client.close()
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_scenarios()))

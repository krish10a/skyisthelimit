from __future__ import annotations

import argparse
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
from brain.planner_sm import PlannerStateMachine
from brain.tools import ToolExecutor
from config import load_config
from ipc.browser_server import BrowserBridgeServer
from ipc.windriver_client import WinDriverClient
from safety.guardrails import Guardrails

RELEASE_EXE = REPO_ROOT / "win-driver" / "bin" / "Release" / "net9.0-windows10.0.19041.0" / "WinDriver.exe"
DEBUG_EXE = REPO_ROOT / "win-driver" / "bin" / "Debug" / "net9.0-windows10.0.19041.0" / "WinDriver.exe"


def pick_windriver_exe() -> Path:
    return RELEASE_EXE if RELEASE_EXE.exists() else DEBUG_EXE


def wait_for_port(host: str, port: int, timeout_s: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.25)
            if s.connect_ex((host, port)) == 0:
                return True
        time.sleep(0.15)
    return False


async def run_scorecard(dry_run: bool) -> int:
    cfg = load_config()
    results: list[tuple[str, str, str]] = []

    exe = pick_windriver_exe()
    flavor = "Release" if exe == RELEASE_EXE else "Debug"
    print(f"Using WinDriver ({flavor}): {exe}")

    proc: subprocess.Popen[bytes] | None = None
    client = WinDriverClient(url=cfg.windriver_ws_url, timeout_s=15.0)
    browser = BrowserBridgeServer(host=cfg.browser_ws_host, port=cfg.browser_ws_port, timeout_s=15.0)

    try:
        # Check 1: WinDriver ping, clipboard_get, WhatsApp focus latency
        if not wait_for_port("127.0.0.1", 18789, timeout_s=0.5):
            proc = subprocess.Popen([str(exe)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if not wait_for_port("127.0.0.1", 18789, timeout_s=10.0):
                results.append(("1. WinDriver Ping & Controls", "FAIL", "Did not bind :18789"))
                _print_scorecard(results)
                return 1

        await client.connect()
        t0 = time.perf_counter()
        ping = await client.ping()
        ping_ms = (time.perf_counter() - t0) * 1000
        indexed = int(ping.get("indexed_apps", 0))
        dpi = ping.get("dpi_mode")
        clip = await client.clipboard_get(max_chars=200)
        wa = await client.launch_or_focus("WhatsApp")
        wa_warm = await client.launch_or_focus("WhatsApp")
        if indexed > 0 and dpi == "PerMonitorV2":
            results.append((
                "1. WinDriver Ping + Clip + WA",
                "PASS",
                f"{flavor} | {ping_ms:.0f}ms | {indexed} apps | clip_ok={clip.get('ok', clip.get('redacted'))} | WA cold={wa.get('elapsed_ms')}ms warm={wa_warm.get('elapsed_ms')}ms",
            ))
        else:
            results.append(("1. WinDriver Ping + Clip + WA", "FAIL", f"ping={ping}"))

        # Check 2: Live BrowserExt
        await browser.start()
        if dry_run:
            results.append(("2. BrowserExt (Gemini tab)", "SKIP", "dry-run"))
        else:
            connected = False
            for _ in range(25):
                if browser.is_connected:
                    connected = True
                    break
                await asyncio.sleep(0.2)
            if not connected:
                results.append(("2. BrowserExt (Gemini tab)", "FAIL", "Chrome ext not connected on :18790"))
            else:
                await browser.ping()
                await browser.open_tab("https://gemini.google.com/app", wait_for_load=True)
                await browser.act("wait_ready", timeout_ms=8000)
                snap = await browser.dom_snapshot()
                editable = [el for el in snap.get("elements", []) if el.get("editable")]
                if editable:
                    results.append(("2. BrowserExt (Gemini tab)", "PASS", f"Found {len(editable)} editable ref(s)"))
                else:
                    results.append(("2. BrowserExt (Gemini tab)", "FAIL", "No editable prompt input found"))

        # Check 3: Live Gemini Live Handshake
        if dry_run:
            results.append(("3. Gemini Live (gemini-live-1)", "SKIP", "dry-run"))
        elif not cfg.gemini_api_key:
            results.append(("3. Gemini Live (gemini-live-1)", "SKIP", "GEMINI_API_KEY missing"))
        else:
            executor = ToolExecutor(cfg, client, browser, Guardrails(cfg))
            mgr = LiveSessionManager(cfg, executor, on_text=lambda s: None)
            t1 = time.perf_counter()
            try:
                reply = await mgr.run_turn("Reply with exactly OK")
                ttfa_ms = (time.perf_counter() - t1) * 1000
                results.append(("3. Gemini Live (gemini-live-1)", "PASS", f"{ttfa_ms:.0f}ms | reply={reply!r}"))
            except Exception as exc:
                results.append(("3. Gemini Live (gemini-live-1)", "FAIL", str(exc)[:80]))

        # Check 4: Live Gear 2 Planner
        if dry_run:
            results.append(("4. Gear 2 Planner (3.8-flash)", "SKIP", "dry-run"))
        elif not cfg.gemini_api_key:
            results.append(("4. Gear 2 Planner (3.8-flash)", "SKIP", "GEMINI_API_KEY missing"))
        else:
            sm = PlannerStateMachine(cfg, client, browser, Guardrails(cfg))
            t2 = time.perf_counter()
            try:
                plan = await sm._default_plan(
                    "Open Gemini in a new tab and ask it to explain WSJF in 2 lines",
                    {"foreground": await client.get_foreground()},
                )
                ms = (time.perf_counter() - t2) * 1000
                results.append(("4. Gear 2 Planner (3.8-flash)", "PASS", f"{ms:.0f}ms | {len(plan.sub_goals)} sub-goals"))
            except Exception as exc:
                results.append(("4. Gear 2 Planner (3.8-flash)", "FAIL", str(exc)[:80]))
    finally:
        await browser.stop()
        await client.close()
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()

    _print_scorecard(results)
    has_fail = any(status == "FAIL" for _, status, _ in results)
    return 1 if has_fail else 0


def _print_scorecard(results: list[tuple[str, str, str]]) -> None:
    print("\n" + "=" * 86)
    print(f"{'CHECK':<34} | {'STATUS':<6} | DETAIL")
    print("-" * 86)
    for name, status, detail in results:
        print(f"{name:<34} | {status:<6} | {detail}")
    print("=" * 86)


def main() -> int:
    parser = argparse.ArgumentParser(description="WinSkydive v1.0 E2E Live Scorecard")
    parser.add_argument("--dry-run", action="store_true", help="CI mode: verify WinDriver Release binary + skip live API/Chrome checks")
    args = parser.parse_args()
    return asyncio.run(run_scorecard(args.dry_run))


if __name__ == "__main__":
    raise SystemExit(main())

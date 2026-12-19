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

from brain.live_session import LiveSessionManager, build_live_config
from brain.tools import ToolExecutor
from config import load_config
from ipc.browser_server import BrowserBridgeServer
from ipc.windriver_client import WinDriverClient
from safety.guardrails import Guardrails

WINDRIVER_EXE = REPO_ROOT / "win-driver" / "bin" / "Debug" / "net9.0-windows" / "WinDriver.exe"


def wait_for_port(host: str, port: int, timeout_s: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.25)
            if s.connect_ex((host, port)) == 0:
                return True
        time.sleep(0.15)
    return False


async def verify_windriver(launch_query: str | None = None) -> bool:
    print("\n=== [1] Live WinDriver Smoke Test ===")
    if not WINDRIVER_EXE.exists():
        print(f"FAIL: WinDriver binary missing: {WINDRIVER_EXE}")
        return False

    proc: subprocess.Popen[bytes] | None = None
    already_up = wait_for_port("127.0.0.1", 18789, timeout_s=0.5)
    if not already_up:
        proc = subprocess.Popen(
            [str(WINDRIVER_EXE)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if not wait_for_port("127.0.0.1", 18789, timeout_s=10.0):
            print("FAIL: WinDriver did not bind 127.0.0.1:18789 within 10s")
            if proc:
                proc.terminate()
            return False

    client = WinDriverClient(url="ws://127.0.0.1:18789", timeout_s=15.0)
    try:
        t0 = time.perf_counter()
        await client.connect()
        ping = await client.ping()
        ping_ms = (time.perf_counter() - t0) * 1000
        print(f"PASS system.ping ({ping_ms:.1f} ms): {ping}")

        indexed = int(ping.get("indexed_apps", 0))
        if indexed <= 0:
            print("FAIL: indexed_apps <= 0")
            return False

        t1 = time.perf_counter()
        app_list = await client.list_apps()
        list_ms = (time.perf_counter() - t1) * 1000
        apps = app_list.get("apps", [])
        windows = app_list.get("windows", [])
        print(f"PASS app.list ({list_ms:.1f} ms): {len(apps)} StartApps, {len(windows)} open windows")

        whatsapp_hits = [a for a in apps if "whatsapp" in (a.get("name", "") + " " + a.get("app_id", "")).lower()]
        if whatsapp_hits:
            print(f"PASS WhatsApp discovered in StartApps: {whatsapp_hits[0]}")
        else:
            print("INFO WhatsApp not found in StartApps on this PC")

        t2 = time.perf_counter()
        fg = await client.get_foreground()
        fg_ms = (time.perf_counter() - t2) * 1000
        print(f"PASS window.get_foreground ({fg_ms:.1f} ms): {fg}")

        target = launch_query or ("WhatsApp" if whatsapp_hits else "Notepad")
        t3 = time.perf_counter()
        launch = await client.launch_or_focus(target)
        launch_ms = (time.perf_counter() - t3) * 1000
        print(f"PASS app.launch_or_focus('{target}') ({launch_ms:.1f} ms): {launch}")

        return True
    except Exception as exc:
        print(f"FAIL WinDriver smoke test error: {exc}")
        return False
    finally:
        await client.close()
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()


async def verify_gemini_config() -> bool:
    print("\n=== [2] Gemini Live SDK Config / Handshake Check ===")
    config = load_config()
    try:
        live_cfg = build_live_config()
        tl = live_cfg.thinking_config.thinking_level if live_cfg.thinking_config else None
        decls = live_cfg.tools[0].function_declarations if live_cfg.tools else []
        print(
            f"PASS LiveConnectConfig constructed | model={config.gemini_live_model} "
            f"| thinking_level={tl} | tools={len(decls or [])}"
        )
    except Exception as exc:
        print(f"FAIL LiveConnectConfig construction failed: {exc}")
        return False

    if not config.gemini_api_key:
        print("SKIP Live API handshake (GEMINI_API_KEY not set in .env yet)")
        return True

    windriver = WinDriverClient(url=config.windriver_ws_url)
    browser = BrowserBridgeServer(host=config.browser_ws_host, port=0)
    executor = ToolExecutor(config, windriver, browser, Guardrails(config))
    mgr = LiveSessionManager(config, executor)
    try:
        res = await mgr.probe_handshake()
        print(f"PASS Gemini Live handshake: {res}")
        return True
    except Exception as exc:
        print(f"FAIL Gemini Live handshake error: {exc}")
        return False


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--windriver-only", action="store_true")
    parser.add_argument("--launch", default=None, help="Optional app query for app.launch_or_focus test")
    args = parser.parse_args()

    ok_wd = await verify_windriver(args.launch)
    ok_gm = True if args.windriver_only else await verify_gemini_config()
    if args.windriver_only:
        ok_gm = await verify_gemini_config()

    overall = ok_wd and ok_gm
    print("\n" + ("OVERALL: PASS" if overall else "OVERALL: FAIL"))
    return 0 if overall else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

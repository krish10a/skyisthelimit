from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from config import load_config
from daemon import AgentHub
from ipc.browser_server import BrowserBridgeServer
from telemetry import LOG_FILE

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)


def _mask_key(val: str) -> str:
    if not val:
        return "MISSING"
    if len(val) <= 10:
        return "SET (masked)"
    return f"{val[:6]}...{val[-4:]}"


async def run_doctor() -> int:
    cfg = load_config()
    repo_root = _HERE.parent
    rel_exe = repo_root / "win-driver" / "bin" / "Release" / "net9.0-windows10.0.19041.0" / "WinDriver.exe"
    dbg_exe = repo_root / "win-driver" / "bin" / "Debug" / "net9.0-windows10.0.19041.0" / "WinDriver.exe"
    models_dir = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "WinSkydive" / "models"
    vad_ok = (models_dir / "silero_vad.onnx").exists()
    asr_ok = (models_dir / "sherpa-onnx-moonshine-tiny-en-int8" / "tokens.txt").exists()

    # Check live browser extension briefly (3s)
    br = BrowserBridgeServer(host=cfg.browser_ws_host, port=cfg.browser_ws_port, timeout_s=3.0)
    ext_status = "OFFLINE (load browser-ext in Chrome)"
    try:
        await br.start()
        for _ in range(15):
            if br.is_connected:
                ext_status = f"CONNECTED (v{br.extension_info.get('version', '?')})"
                break
            await asyncio.sleep(0.2)
    except OSError:
        ext_status = "PORT IN USE (daemon may already be running)"
    finally:
        await br.stop()

    print("=" * 72)
    print(" WinSkydive --doctor")
    print("-" * 72)
    print(f" WinDriver Release : {'OK' if rel_exe.exists() else 'MISSING'} ({rel_exe.name})")
    print(f" WinDriver Debug   : {'OK' if dbg_exe.exists() else 'MISSING'}")
    print(f" GEMINI_API_KEY    : {_mask_key(cfg.gemini_api_key)}")
    print(f" NVIDIA_API_KEY    : {_mask_key(cfg.nvidia_api_key)} ({cfg.nvidia_grounder_model})")
    print(f" Voice Models CPU  : {'OK' if (vad_ok and asr_ok) else 'MISSING'} (Silero VAD={vad_ok}, Moonshine={asr_ok})")
    print(f" Chrome browser-ext: {ext_status}")
    print(f" Audit Log Path    : {LOG_FILE}")
    print("=" * 72)
    return 0


async def run_cli() -> None:
    config = load_config()
    hub = AgentHub(config, cli_confirm_fallback=True)
    wd_status = await hub.start()

    print("=" * 64)
    print(" WinSkydive CLI (v1.0 — Gear 0 / 1 / 2 + WPF Pill Hub)")
    print(f" [WinDriver: {wd_status}]")
    print(f" [BrowserExt: Listening on ws://{config.browser_ws_host}:{hub.browser.port}]")
    print(f" [Gear 1: {config.gemini_live_model} | Gear 2: {config.gemini_planner_model}]")
    print(f" [Grounder: {config.nvidia_grounder_model if config.nvidia_api_key else config.grounder_fallback_model}]")
    print(f" [API Key: {'set' if config.gemini_api_key else 'MISSING'}]")
    print(" Type a command here or press Ctrl+Space for the floating pill.")
    print("=" * 64)

    loop = asyncio.get_running_loop()
    try:
        while True:
            try:
                user_text = await loop.run_in_executor(None, lambda: input("\nyou> "))
            except (EOFError, KeyboardInterrupt):
                break

            user_text = user_text.strip()
            if not user_text:
                continue
            if user_text.lower() in ("exit", "quit", ":q"):
                break

            await hub.handle_command(user_text)
    finally:
        await hub.stop()
        print("\nBye.")


def main() -> int:
    parser = argparse.ArgumentParser(description="WinSkydive CLI")
    parser.add_argument("--doctor", action="store_true", help="Print WinSkydive diagnostic health table")
    args = parser.parse_args()
    if args.doctor:
        return asyncio.run(run_doctor())
    asyncio.run(run_cli())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

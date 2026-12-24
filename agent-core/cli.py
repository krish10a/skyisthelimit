from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from config import load_config
from daemon import AgentHub
from ipc.browser_server import BrowserBridgeServer
from telemetry import LOG_DIR, LOG_FILE, TRACE_FILE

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


def _format_trace_line(raw: str) -> tuple[dict | None, str]:
    try:
        rec = json.loads(raw)
        ts = str(rec.get("ts", ""))[11:19]
        lvl = str(rec.get("level", "INFO"))
        comp = str(rec.get("component", "?"))
        tid = str(rec.get("trace_id", "sys"))
        ev = str(rec.get("event", ""))
        ems = rec.get("elapsed_ms")
        ems_s = f" ({ems:.0f}ms)" if isinstance(ems, (int, float)) else ""
        data = rec.get("data") or {}
        data_s = f" {json.dumps(data, ensure_ascii=False)}" if data else ""
        return rec, f"{ts} [{lvl:<5}] [{comp:<9}] ({tid}) {ev}{ems_s}{data_s}"
    except Exception:
        return None, raw.rstrip()


def run_logs(args: argparse.Namespace) -> int:
    if args.open:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            subprocess.Popen(["explorer.exe", str(LOG_DIR)])
        print(f"Opened log folder: {LOG_DIR}")
        return 0

    target = TRACE_FILE if TRACE_FILE.exists() else LOG_FILE
    if not target.exists():
        print(f"No log file found yet at {TRACE_FILE} (or {LOG_FILE}).")
        return 0

    def _matches(rec: dict | None, raw: str) -> bool:
        if rec is None:
            return not args.errors and not args.component and not args.trace
        if args.component and str(rec.get("component", "")).lower() != args.component.lower():
            return False
        if args.errors and str(rec.get("level", "")).upper() not in ("WARN", "ERROR"):
            return False
        if args.trace and str(rec.get("trace_id", "")) != args.trace:
            return False
        return True

    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    matched: list[str] = []
    for ln in lines:
        rec, formatted = _format_trace_line(ln)
        if _matches(rec, ln):
            matched.append(formatted)
    for out in matched[-args.tail :]:
        print(out)

    if args.follow:
        print(f"--- Following {target} (Ctrl+C to stop) ---")
        with target.open("r", encoding="utf-8", errors="replace") as fh:
            fh.seek(0, os.SEEK_END)
            try:
                while True:
                    ln = fh.readline()
                    if not ln:
                        time.sleep(0.25)
                        continue
                    rec, formatted = _format_trace_line(ln)
                    if _matches(rec, ln):
                        print(formatted, flush=True)
            except KeyboardInterrupt:
                pass
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="WinSkydive CLI")
    parser.add_argument("--doctor", action="store_true", help="Print WinSkydive diagnostic health table")
    parser.add_argument("--logs", action="store_true", help="Inspect unified WinSkydive debug trace logs")
    parser.add_argument("--tail", type=int, default=50, help="Number of matching log lines to show (default 50)")
    parser.add_argument("--component", type=str, default=None, help="Filter logs by component (e.g. windriver, live, ui, gear0)")
    parser.add_argument("--errors", action="store_true", help="Show only WARN/ERROR lines")
    parser.add_argument("--trace", type=str, default=None, help="Filter logs by trace_id")
    parser.add_argument("--follow", action="store_true", help="Tail log file live")
    parser.add_argument("--open", action="store_true", help="Open %%LOCALAPPDATA%%\\WinSkydive\\logs in Explorer")
    parser.add_argument("--skills", action="store_true", help="List loaded declarative skills")
    parser.add_argument("--memory", action="store_true", help="Show procedural memory stats")
    parser.add_argument("--memory-clear", action="store_true", help="Clear all procedural memory")
    args = parser.parse_args()
    if args.doctor:
        return asyncio.run(run_doctor())
    if args.skills:
        from skills.skill_loader import load_skills
        skills = load_skills()
        for s in skills:
            print(f"- {s.name}: {s.description} (triggers: {', '.join(s.triggers)})")
        print(f"Total skills: {len(skills)}")
        return 0
    if args.memory or args.memory_clear:
        from memory.procedural_store import ProceduralStore
        store = ProceduralStore()
        if args.memory_clear:
            store.clear_all()
            print("Procedural memory cleared.")
        print(f"Memory stats: {store.stats()} (db: {store.db_path})")
        return 0
    if args.logs or args.open:
        return run_logs(args)
    asyncio.run(run_cli())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

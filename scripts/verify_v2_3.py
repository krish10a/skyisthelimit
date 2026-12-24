from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
_AGENT = _REPO / "agent-core"
if str(_AGENT) not in sys.path:
    sys.path.insert(0, str(_AGENT))

from ipc.windriver_client import WinDriverClient
from telemetry import LOG_DIR, TRACE_FILE

RELEASE_EXE = _REPO / "win-driver" / "bin" / "Release" / "net9.0-windows10.0.19041.0" / "WinDriver.exe"
WINDRIVER_LOG = LOG_DIR / "windriver.log"
WEBVIEW_ERR_LOG = LOG_DIR / "webview2_errors.log"


async def wait_ready(wd: WinDriverClient, timeout_s: float = 12.0) -> dict:
    deadline = time.perf_counter() + timeout_s
    last_err = None
    while time.perf_counter() < deadline:
        try:
            await wd.connect(timeout_s=2.0)
            return await wd.ping()
        except Exception as exc:
            last_err = exc
            await asyncio.sleep(0.3)
    raise RuntimeError(f"WinDriver did not start in time: {last_err}")


async def main() -> int:
    print("=" * 68)
    print(" WinSkydive v2.3.0 Live Verification Suite")
    print("=" * 68)

    # Clear old WebView2 error log to measure clean boot
    if WEBVIEW_ERR_LOG.exists():
        WEBVIEW_ERR_LOG.unlink()

    proc = subprocess.Popen([str(RELEASE_EXE)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wd = WinDriverClient(timeout_s=15.0)
    passed = 0
    total = 5
    try:
        ping = await wait_ready(wd)
        print(f"[INFO] WinDriver ready | apps={ping.get('indexed_apps')} | dpi={ping.get('dpi_mode')}")
        await asyncio.sleep(1.5)  # Allow WebView2 Sky is the Limit UI to load

        # 1. Notepad open + clean app.close
        await wd.launch_or_focus("notepad")
        await asyncio.sleep(0.9)
        res = await wd.app_close("notepad", force=False)
        ok1 = res.get("status") in ("closed", "not_running")
        print(f"[1/5] Notepad app.close     : {'PASS' if ok1 else 'FAIL'} | {res}")
        if ok1:
            passed += 1

        # 2. Protected shell / self block
        res_self = await wd.app_close("WinDriver", force=True)
        res_exp = await wd.app_close("dwm", force=True)
        ok2 = res_self.get("status") in ("blocked", "not_found", "not_running", "protected") and res_exp.get("status") in (
            "blocked", "not_found", "not_running", "protected"
        )
        print(f"[2/5] Safety blocklist      : {'PASS' if ok2 else 'FAIL'} | self={res_self.get('status')} dwm={res_exp.get('status')}")
        if ok2:
            passed += 1

        # 3. WhatsApp UWP close check (launch -> wait -> app.close)
        try:
            await wd.launch_or_focus("whatsapp")
            await asyncio.sleep(2.5)
            res_wa = await wd.app_close("whatsapp", force=False)
            ok3 = res_wa.get("status") in ("closed", "not_running")
            print(f"[3/5] WhatsApp UWP close    : {'PASS' if ok3 else 'FAIL'} | {res_wa}")
            if ok3:
                passed += 1
        except Exception as exc:
            print(f"[3/5] WhatsApp UWP close    : FAIL | {exc}")

        # 4. WebView2 Sky is the Limit UI state/review transitions + 0 JS errors
        await wd.ui_set_state("listening", "Testing v2.3.0 UI", "Live")
        await wd.ui_set_voice_level(0.6, "Hello WinSkydive", "live")
        await asyncio.sleep(0.4)
        await wd.ui_show_review("rev_v23", "Test Tier 2 Review", "Verify button layout", tier=2)
        await asyncio.sleep(0.4)
        await wd.ui_hide_review("rev_v23")
        await wd.ui_set_state("idle", None, None)
        await asyncio.sleep(0.4)
        js_errs = ""
        if WEBVIEW_ERR_LOG.exists():
            js_errs = WEBVIEW_ERR_LOG.read_text(encoding="utf-8", errors="replace").strip()
        ok4 = len(js_errs) == 0
        print(f"[4/5] WebView2 0 JS errors  : {'PASS' if ok4 else 'FAIL'} | js_errors={0 if ok4 else len(js_errs.splitlines())}")
        if not ok4:
            print(f"      {js_errs[:400]}")
        if ok4:
            passed += 1

        # 5. windriver.log present & populated
        await asyncio.sleep(0.3)
        wd_log_ok = WINDRIVER_LOG.exists() and WINDRIVER_LOG.stat().st_size > 0
        print(f"[5/5] windriver.log active  : {'PASS' if wd_log_ok else 'FAIL'} | path={WINDRIVER_LOG}")
        if wd_log_ok:
            passed += 1

    finally:
        await wd.close()
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except Exception:
            proc.kill()

    print("-" * 68)
    print(f" Result: {passed}/{total} PASS")
    print("=" * 68)
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

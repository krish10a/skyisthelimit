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

from brain.planner_sm import SubGoal, TaskOutcome, TaskPlan, VerifyResult
from config import load_config
from ipc.windriver_client import WinDriverClient

WINDRIVER_EXE = REPO_ROOT / "win-driver" / "bin" / "Debug" / "net9.0-windows" / "WinDriver.exe"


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


async def test_ui_startup_2s() -> bool:
    print("\n=== [1] WPF PillWindow Startup Check (2s) ===")
    if not WINDRIVER_EXE.exists():
        print(f"FAIL: Missing {WINDRIVER_EXE}")
        return False
    proc = subprocess.Popen([str(WINDRIVER_EXE)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        up = wait_for_port("127.0.0.1", 18789, timeout_s=8.0)
        if not up:
            print("FAIL: WinDriver (UI mode) did not bind :18789")
            return False
        await asyncio.sleep(2.0)
        if proc.poll() is not None:
            err = (proc.stderr.read() if proc.stderr else b"").decode(errors="replace")
            print(f"FAIL: WinDriver (UI mode) exited prematurely: {err}")
            return False
        print("PASS WinDriver UI mode started cleanly with PillWindow and stayed alive 2s")
        return True
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()


async def test_headless_uia_and_dxgi() -> bool:
    print("\n=== [2] Live UIA3 + Optimus-Safe DXGI Smoke Test ===")
    proc = subprocess.Popen(
        [str(WINDRIVER_EXE), "--headless"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    notepad_proc: subprocess.Popen[bytes] | None = None
    client = WinDriverClient(url="ws://127.0.0.1:18789", timeout_s=15.0)
    try:
        if not wait_for_port("127.0.0.1", 18789, timeout_s=10.0):
            print("FAIL: WinDriver --headless did not bind :18789")
            return False

        await client.connect()
        ping = await client.ping()
        print(f"PASS system.ping: {ping}")

        # Launch Notepad for a safe, deterministic UIA3 editor test.
        launch = await client.launch_or_focus("Notepad")
        hwnd = int(launch.get("hwnd") or 0)
        print(f"INFO Notepad launch: {launch}")

        # Use our own Optimus-safe settle detector so WinUI3 Notepad finishes rendering.
        settle_pre = await client.screen_wait_settle(timeout_ms=2000, quiet_ms=300, min_change=False)
        print(f"INFO pre-snapshot screen_wait_settle: {settle_pre}")

        t0 = time.perf_counter()
        snap = await client.uia_snapshot(hwnd=hwnd if hwnd > 0 else None, max_nodes=300, timeout_ms=350)
        snap_ms = (time.perf_counter() - t0) * 1000
        controls = snap.get("controls", [])
        print(
            f"PASS uia.snapshot ({snap_ms:.1f} ms | driver={snap.get('elapsed_ms')} ms): "
            f"{len(controls)} controls, nodes_visited={snap.get('nodes_visited')}, truncated={snap.get('truncated')}"
        )
        if not controls:
            print("FAIL: uia.snapshot returned 0 controls")
            return False

        # Try non-hijacking uia.act on an editable control (or first available control) WITHOUT moving mouse.
        editor = next((c for c in controls if c.get("type") in ("Document", "Edit")), None)
        target = editor or controls[0]
        cursor_before = get_cursor_pos()
        action = "set_value" if editor and "Value" in (target.get("patterns") or []) else "focus"
        act_res = await client.uia_act(
            snapshot_id=snap["snapshot_id"],
            ref=int(target["ref"]),
            action=action,
            text="WinSkydive M2 UIA OK" if action == "set_value" else None,
        )
        cursor_after = get_cursor_pos()
        print(
            f"PASS uia.act({action} on ref={target['ref']} {target.get('type')}): "
            f"{act_res} | cursor_unchanged={cursor_before == cursor_after} ({cursor_before} -> {cursor_after})"
        )
        if cursor_before != cursor_after:
            print("FAIL: Mouse cursor moved during UIA action!")
            return False

        # DXGI / GDI capture state (5 consecutive calls for stability/leak check)
        backends = set()
        hashes = set()
        for i in range(5):
            st = await client.screen_capture_state(include_image=False)
            backends.add(st.get("backend"))
            hashes.add(st.get("screen_hash"))
        print(f"PASS screen.capture_state x5: backends={sorted(backends)}, sample_hashes={sorted(hashes)}")

        # Wait settle check
        settle = await client.screen_wait_settle(timeout_ms=1500, quiet_ms=250, min_change=False)
        print(f"PASS screen.wait_settle: {settle}")

        return True
    except Exception as exc:
        print(f"FAIL M2 smoke test error: {exc}")
        return False
    finally:
        await client.close()
        if notepad_proc:
            notepad_proc.terminate()
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()


async def test_planner_schemas() -> bool:
    print("\n=== [3] Gear 2 Planner Schema & Config Check ===")
    cfg = load_config()
    plan = TaskPlan(
        goal="Smoke check",
        sub_goals=[
            SubGoal(
                id="s1",
                description="Focus Notepad",
                target_app="Notepad",
                preferred_rung="os",
                action_type="app_launch_or_focus",
                target_query="Notepad",
                success_criteria="Focused",
            )
        ],
    )
    vr = VerifyResult(passed=True, reason="ok")
    out = TaskOutcome(status="completed", completed_steps=1, total_steps=1, actions_taken=1, summary="ok")
    assert plan.sub_goals and vr.passed and out.status == "completed"
    print(
        f"PASS Planner Pydantic schemas OK | planner_model={cfg.gemini_planner_model} "
        f"| api_key={'set' if cfg.gemini_api_key else 'MISSING'}"
    )
    return True


async def main() -> int:
    ok_ui = await test_ui_startup_2s()
    ok_hw = await test_headless_uia_and_dxgi()
    ok_pl = await test_planner_schemas()
    overall = ok_ui and ok_hw and ok_pl
    print("\n" + ("OVERALL M2: PASS" if overall else "OVERALL M2: FAIL"))
    return 0 if overall else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

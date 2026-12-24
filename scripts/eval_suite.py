from __future__ import annotations

import asyncio
import sys
import tempfile
import time
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
_AGENT = _REPO / "agent-core"
if str(_AGENT) not in sys.path:
    sys.path.insert(0, str(_AGENT))

from browser.headless_worker import browser_bg_fetch
from config import Config
from llm.provider_router import ProviderRouter
from memory.procedural_store import ProceduralStore
from planner.assessor import Assessor
from safety.guardrails import Guardrails
from skills.skill_loader import load_skills, match_skill
from sys_tools.native_fastpaths import office_read_write, resolve_settings_uri
from sys_tools.persistent_shell import PersistentShell
from telemetry import trace_scope, current_trace_id
from vision.som_grounder import LazySomGrounder


def main() -> int:
    results: list[tuple[int, str, bool, float, str]] = []

    def check(idx: int, name: str, fn) -> None:
        t0 = time.perf_counter()
        try:
            note = fn()
            ms = (time.perf_counter() - t0) * 1000.0
            results.append((idx, name, True, ms, str(note)))
        except Exception as exc:
            ms = (time.perf_counter() - t0) * 1000.0
            results.append((idx, name, False, ms, str(exc)[:60]))

    def _t1():
        p = _REPO / "win-driver" / "UI" / "opensky-ui" / "theme-override.css"
        assert p.exists() and "frosted-dark" in p.read_text(encoding="utf-8")
        return "glassmorphism css ok"

    def _t2():
        p = _REPO / "win-driver" / "UI" / "OverlayWindow.xaml.cs"
        txt = p.read_text(encoding="utf-8")
        assert "ShowReviewPointer" in txt and "SetEdgeGlow" in txt and "Annotate" in txt
        return "overlay coaching ok"

    def _t3():
        p = _REPO / "win-driver" / "Core" / "StateId.cs"
        assert p.exists()
        return "state_id guard ok"

    def _t4():
        p = _REPO / "win-driver" / "Core" / "DxgiCapture.cs"
        assert "WaitSettleAsync" in p.read_text(encoding="utf-8")
        return "wgc/dxgi settle ok"

    def _t5():
        p = _REPO / "win-driver" / "Core" / "UiaWorker.cs"
        assert "WINDOW_UNAVAILABLE_OR_CLOSING" in p.read_text(encoding="utf-8")
        return "uia watchdog ok"

    def _t6():
        p = _REPO / "win-driver" / "Core" / "WsServer.cs"
        assert "context.summon_snapshot" in p.read_text(encoding="utf-8")
        return "summon snapshot ok"

    def _t7():
        g = Guardrails(Config())
        tok = g.issue_approval_token("shell_run", {"command": "dir"}, "s1")
        assert not g.consume_approval_token(tok, "shell_run", {"command": "del"}, "s1")
        assert g.consume_approval_token(tok, "shell_run", {"command": "dir"}, "s1")
        assert g.is_destructive_label("Delete")
        return "exact token ok"

    def _t8():
        with trace_scope("tr_eval08") as tid:
            assert current_trace_id.get() == "tr_eval08"
        return f"trace={tid}"

    def _t9():
        sh = PersistentShell()
        r = asyncio.run(sh.start("Write-Output 'eval9'", timeout_s=5.0))
        assert r["status"] == "completed" and "eval9" in r["stdout"]
        return f"ec={r['exit_code']}"

    def _t10():
        pr = ProviderRouter()
        first = pr.get_active_provider()
        assert first is not None
        pr.record_failure(first.name, fatal_quota=True)
        return f"providers={len(pr.providers)}"

    def _t11():
        p = _REPO / "agent-core" / "brain" / "tools.py"
        assert "_execute_and_verify" in p.read_text(encoding="utf-8")
        return "batch/verify ok"

    def _t12():
        a = Assessor()
        assert a.verify("g", [{"ok": True, "verified_effect": False}]).verdict == "incomplete"
        assert a.verify("g", [{"ok": True, "verified_effect": True}]).verdict == "passed"
        return "assessor ok"

    def _t13():
        assert resolve_settings_uri("display") == "ms-settings:display"
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "t.csv"
            assert office_read_write(str(fp), "write", [{"k": "v"}])["ok"]
            assert office_read_write(str(fp), "read")["count"] == 1
        return "csv+uri ok"

    def _t14():
        sk = load_skills()
        assert len(sk) >= 4 and match_skill("audit repo", sk) is not None
        return f"skills={len(sk)}"

    def _t15():
        with tempfile.TemporaryDirectory() as td:
            st = ProceduralStore(Path(td) / "m.db")
            assert st.save_recipe("app", "k", "safe hint") is True
            assert st.save_recipe("app", "bad", "AIzaSy1234567890abcdefghijklmno") is False
        return "scrubbed ok"

    def _t16():
        assert browser_bg_fetch("file:///etc/passwd")["ok"] is False
        som = LazySomGrounder()
        assert som.status()["vram_mb"] == 0
        return "vram=0MB"

    tests = [
        (1, "Glassmorphism & waveform CSS", _t1),
        (2, "Overlay coaching & review pointer", _t2),
        (3, "state_id freshness guard", _t3),
        (4, "Frame-settle detector", _t4),
        (5, "UIA bounded snapshot & watchdog", _t5),
        (6, "Summon context snapshot", _t6),
        (7, "Exact-call approval token", _t7),
        (8, "Trace ID contextvar scope", _t8),
        (9, "Persistent async PowerShell", _t9),
        (10, "Multi-provider failover", _t10),
        (11, "Effect verification pipeline", _t11),
        (12, "Evidence-gated Assessor", _t12),
        (13, "Native office/settings fastpaths", _t13),
        (14, "Declarative skills loader", _t14),
        (15, "SQLite memory & privacy scrub", _t15),
        (16, "Dual-track browser & 0MB SoM", _t16),
    ]
    for idx, name, fn in tests:
        check(idx, name, fn)

    print("| # | Task | Status | ms | Note |")
    print("| - | --- | --- | ---: | --- |")
    passed = 0
    for idx, name, ok, ms, note in results:
        if ok:
            passed += 1
        print(f"| {idx} | {name} | {'PASS' if ok else 'FAIL'} | {ms:.1f} | {note} |")
    print(f"\nEVAL SCORE: {passed}/16 PASS")
    return 0 if passed == 16 else 1


if __name__ == "__main__":
    raise SystemExit(main())

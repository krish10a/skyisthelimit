from __future__ import annotations

import asyncio
import sys
from pathlib import Path

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from browser.headless_worker import browser_bg_fetch
from config import Config
from llm.provider_router import ProviderRouter
from memory.procedural_store import ProceduralStore, scrub_sensitive
from planner.assessor import Assessor
from safety.guardrails import Guardrails, compute_approval_token
from skills.skill_loader import load_skills, match_skill
from sys_tools.native_fastpaths import office_read_write, resolve_settings_uri
from sys_tools.persistent_shell import PersistentShell
from vision.som_grounder import LazySomGrounder


def test_exact_call_approval_token_and_destructive_labels():
    g = Guardrails(Config())
    args = {"command": "echo hi"}
    tok = g.issue_approval_token("shell_run", args, state_id="st_1")
    # Mutated args must fail
    assert g.consume_approval_token(tok, "shell_run", {"command": "rm -rf"}, state_id="st_1") is False
    # Changed state_id must fail
    assert g.consume_approval_token(tok, "shell_run", args, state_id="st_2") is False
    # Exact match succeeds once (single-use)
    assert g.consume_approval_token(tok, "shell_run", args, state_id="st_1") is True
    assert g.consume_approval_token(tok, "shell_run", args, state_id="st_1") is False

    assert g.is_destructive_label("Send message") is True
    assert g.is_destructive_label("Cancel") is False


def test_persistent_shell_cwd_and_poll():
    sh = PersistentShell()

    async def _run():
        r = await sh.start("Write-Output 'hello_v3'", timeout_s=5.0)
        assert r["status"] == "completed"
        assert "hello_v3" in r["stdout"]
        assert r["exit_code"] == 0
        polled = sh.poll(r["op_id"])
        assert polled["status"] == "completed"

    asyncio.run(_run())


def test_provider_router_circuit_breaker():
    pr = ProviderRouter(cooldown_s=60.0, max_failures=2)
    assert len(pr.providers) >= 1
    first = pr.get_active_provider()
    assert first is not None
    pr.record_failure(first.name, fatal_quota=True)
    nxt = pr.get_active_provider()
    assert nxt is None or nxt.name != first.name


def test_assessor_evidence_gates():
    a = Assessor()
    assert a.verify("goal", []).verdict == "incomplete"
    assert a.verify("goal", [{"ok": False, "error": "boom"}]).verdict == "failed"
    assert a.verify("goal", [{"ok": True, "verified_effect": False}]).verdict == "incomplete"
    assert a.verify("goal", [{"ok": True, "verified_effect": True}], {"exit_code": 0}).verdict == "passed"


def test_native_fastpaths_csv_and_settings_uri(tmp_path: Path):
    assert resolve_settings_uri("wifi") == "ms-settings:network-wifi"
    csv_path = tmp_path / "sample.csv"
    w = office_read_write(str(csv_path), action="write", rows=[{"a": "1", "b": "2"}])
    assert w["ok"] is True
    r = office_read_write(str(csv_path), action="read")
    assert r["ok"] is True and r["count"] == 1 and r["rows"][0]["a"] == "1"


def test_skills_loader_and_matching():
    skills = load_skills()
    assert len(skills) >= 4
    m = match_skill("please audit repo health", skills)
    assert m is not None and m.name == "repo-audit"
    assert match_skill("make me a sandwich", skills) is None


def test_procedural_memory_privacy_scrubber(tmp_path: Path):
    db = tmp_path / "mem.db"
    store = ProceduralStore(db_path=db)
    assert store.save_recipe("notepad", "open_file", "Use Ctrl+O shortcut") is True
    assert len(store.get_recipes("notepad")) == 1
    # Must reject API keys / secrets outright
    assert store.save_recipe("chrome", "auth", "key=AIzaSy1234567890abcdefghijklmno") is False
    _, had_redaction = scrub_sensitive("password=supersecret")
    assert had_redaction is True
    store.clear_all()
    assert store.stats()["app_recipes"] == 0


def test_lazy_som_grounder_idle_zero_vram():
    som = LazySomGrounder()
    st = som.status()
    assert st["enabled"] is False
    assert st["loaded"] is False
    assert st["vram_mb"] == 0
    assert som.can_activate() is False


def test_browser_bg_fetch_rejects_invalid_scheme():
    res = browser_bg_fetch("file:///C:/Windows/win.ini")
    assert res["ok"] is False
    assert res["error"] == "INVALID_URL_SCHEME"

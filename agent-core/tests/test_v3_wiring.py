from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

_REPO = Path(__file__).resolve().parents[2]
_AGENT_CORE = _REPO / "agent-core"
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from config import Config
from daemon import AgentHub
from ipc.windriver_client import WinDriverClient


def test_windriver_client_v3_helpers_wired():
    wd = WinDriverClient()
    wd.call = AsyncMock(return_value={"ok": True})  # type: ignore[method-assign]

    async def _run():
        await wd.state_get()
        await wd.capture_wait_settled(sample_ms=60, stable_frames=2, timeout_ms=1000)
        await wd.context_summon_snapshot()
        await wd.uia_invoke_ref(1, "st_abc", "invoke", expected_state_id="st_abc")
        await wd.overlay_annotate([{"kind": "label", "x": 10, "y": 10, "text": "Hi"}])
        await wd.overlay_edge_glow(True)
        await wd.overlay_show_review_pointer(100, 200, "Send")
        await wd.input_set_grace_window(1000)

        methods = [c.args[0] for c in wd.call.call_args_list]
        assert methods == [
            "state.get",
            "capture.wait_settled",
            "context.summon_snapshot",
            "uia.invoke_ref",
            "overlay.annotate",
            "overlay.edge_glow",
            "overlay.show_review_pointer",
            "input.set_grace_window",
        ]

    asyncio.run(_run())


def test_daemon_wake_standby_unloads_som_grounder():
    cfg = Config(wake_word_enabled=False)
    hub = AgentHub(cfg, cli_confirm_fallback=False)
    hub.som_grounder._model = object()
    assert hub.som_grounder.is_loaded is True

    async def _run():
        await hub.enter_wake_standby(reason="test")
        assert hub.som_grounder.is_loaded is False

    asyncio.run(_run())


def test_cli_skills_and_memory_flags():
    py = _AGENT_CORE / ".venv" / "Scripts" / "python.exe"
    cli = _AGENT_CORE / "cli.py"

    r_skills = subprocess.run([str(py), str(cli), "--skills"], capture_output=True, text=True, check=False)
    assert r_skills.returncode == 0
    assert "Total skills:" in r_skills.stdout

    r_mem = subprocess.run([str(py), str(cli), "--memory"], capture_output=True, text=True, check=False)
    assert r_mem.returncode == 0
    assert "Memory stats:" in r_mem.stdout


def test_daemon_memory_clear_ipc():
    cfg = Config(wake_word_enabled=False)
    hub = AgentHub(cfg, cli_confirm_fallback=False)
    hub._on_windriver_event("memory.clear", {})
    # Must not raise


def test_daemon_apply_settings_v3_flags():
    cfg = Config(wake_word_enabled=False)
    hub = AgentHub(cfg, cli_confirm_fallback=False)
    hub.apply_settings({"edge_glow": True, "enable_som": False})
    assert hub.edge_glow is True
    assert hub.som_grounder.enabled is False


def test_planner_build_task_context_uses_skill_and_provider():
    from brain.planner_sm import PlannerStateMachine
    from safety.guardrails import Guardrails
    cfg = Config()
    pm = PlannerStateMachine(cfg, MagicMock(), MagicMock(), Guardrails(cfg))
    ctx = pm.build_task_context("please audit repo health")
    assert "[Skill: repo-audit]" in ctx


def test_planner_assess_completion_delegates_to_assessor():
    from brain.planner_sm import PlannerStateMachine
    from safety.guardrails import Guardrails
    cfg = Config()
    pm = PlannerStateMachine(cfg, MagicMock(), MagicMock(), Guardrails(cfg))
    res = pm.assess_completion("goal", [{"ok": True, "verified_effect": True}], {"exit_code": 0})
    assert res.verdict == "passed"


def test_guardrails_exact_token_rejects_mutation():
    from safety.guardrails import Guardrails
    g = Guardrails(Config())
    tok = g.issue_approval_token("shell_run", {"command": "dir"}, state_id="s1")
    assert g.consume_approval_token(tok, "shell_run", {"command": "del /s"}, state_id="s1") is False
    assert g.consume_approval_token(tok, "shell_run", {"command": "dir"}, state_id="s1") is True


def test_planner_speculative_batch_aborts_on_stale_state():
    from brain.planner_sm import PlannerStateMachine
    from safety.guardrails import Guardrails
    wd = MagicMock()
    wd.capture_wait_settled = AsyncMock(return_value={"settled": True})
    pm = PlannerStateMachine(Config(), wd, MagicMock(), Guardrails(Config()))

    calls = []

    async def fake_exec(tool, args):
        calls.append(tool)
        if len(calls) == 2:
            return {"ok": False, "error": "STALE_STATE"}
        return {"ok": True}

    async def _run():
        res = await pm.execute_speculative_batch(
            [{"tool": "t1"}, {"tool": "t2"}, {"tool": "t3"}],
            expected_state_id="st_1",
            executor=fake_exec,
        )
        assert res["ok"] is False
        assert res["aborted_reason"] == "STALE_STATE"
        assert calls == ["t1", "t2"]
        wd.capture_wait_settled.assert_awaited_once()

    asyncio.run(_run())


def test_planner_in_flight_reconciles_on_transport_error():
    from brain.planner_sm import PlannerStateMachine
    from safety.guardrails import Guardrails
    wd = MagicMock()
    wd.state_get = AsyncMock(return_value={"state_id": "st_reconciled"})
    wd.capture_wait_settled = AsyncMock(return_value={"settled": True})
    pm = PlannerStateMachine(Config(), wd, MagicMock(), Guardrails(Config()))

    async def failing_exec(tool, args):
        raise ConnectionError("1008 drop")

    async def _run():
        res = await pm.execute_speculative_batch(
            [{"tool": "shell_start", "args": {"command": "echo hi"}}],
            expected_state_id="st_1",
            executor=failing_exec,
        )
        assert res["ok"] is False
        assert res["aborted_reason"] == "TRANSPORT_UNCERTAIN"
        wd.state_get.assert_awaited_once()

    asyncio.run(_run())


def test_daemon_local_voice_fallback_and_edge_glow():
    cfg = Config(wake_word_enabled=False)
    hub = AgentHub(cfg, cli_confirm_fallback=False)
    hub.windriver = MagicMock()
    hub.windriver.is_connected = True
    hub.windriver.overlay_edge_glow = AsyncMock()
    hub.tool_executor.execute = AsyncMock(return_value={"ok": True, "result": {"status": "focused"}})

    async def _run():
        res = await hub.handle_local_voice_fallback("open notepad")
        assert res["ok"] is True
        hub.edge_glow = True
        await hub._safe_edge_glow(True)
        await hub._safe_edge_glow(False)
        assert hub.windriver.overlay_edge_glow.await_count == 2

    asyncio.run(_run())

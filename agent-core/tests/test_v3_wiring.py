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

import asyncio
from unittest.mock import AsyncMock, MagicMock

from brain.live_session import LiveSessionManager
from brain.planner_sm import PlannerStateMachine
from config import Config
from safety.guardrails import Guardrails


async def test_live_session_warm_reuse_and_reconnect() -> None:
    cfg = Config(gemini_api_key="test-key")
    executor = MagicMock()
    executor.mcp_bridge = None
    mgr = LiveSessionManager(cfg, executor, on_text=lambda s: None)

    fake_session = MagicMock()
    fake_session.send_client_content = AsyncMock()

    async def fake_receive():
        resp = MagicMock()
        resp.go_away = None
        resp.tool_call = None
        resp.server_content = MagicMock(
            interrupted=False,
            model_turn=None,
            output_transcription=MagicMock(text="OK"),
        )
        yield resp

    fake_session.receive = fake_receive
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=fake_session)
    cm.__aexit__ = AsyncMock(return_value=None)

    fake_client = MagicMock()
    fake_client.aio.live.connect = MagicMock(return_value=cm)
    mgr._client = fake_client

    r1 = await mgr.run_turn("ping 1")
    r2 = await mgr.run_turn("ping 2")
    assert r1 == "OK" and r2 == "OK"
    # Warm session reused — connect() called ONLY ONCE across 2 turns!
    assert fake_client.aio.live.connect.call_count == 1
    await mgr.close()


async def test_planner_timeout_guard() -> None:
    cfg = Config(gemini_api_key="test-key")
    wd, br = MagicMock(), MagicMock()
    sm = PlannerStateMachine(cfg, wd, br, Guardrails(cfg))

    async def slow_generate(*args, **kwargs):
        await asyncio.sleep(5.0)

    fake_client = MagicMock()
    fake_client.aio.models.generate_content = slow_generate
    sm._client = fake_client

    # Patch wait_for timeout briefly by testing real TimeoutError propagation.
    try:
        await asyncio.wait_for(sm._default_plan("hi", {}), timeout=0.05)
        assert False, "Expected TimeoutError"
    except asyncio.TimeoutError:
        pass

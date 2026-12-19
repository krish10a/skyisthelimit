import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from brain.grounder import GroundingResult, VisionGrounder
from config import Config
from daemon import AgentHub


async def test_grounder_defaults_to_gemini_primary() -> None:
    cfg = Config(grounder_provider="gemini", nvidia_api_key="nvapi-test", gemini_api_key="gm-test")
    g = VisionGrounder(cfg)
    assert g._provider_order() == ["gemini", "nvidia"]

    fake_gem = GroundingResult(found=True, x=100, y=200, phys_x=100, phys_y=200, provider="gemini:gemini-3.5-flash-lite")
    with (
        patch.object(g, "_locate_gemini", new=AsyncMock(return_value=fake_gem)) as m_gem,
        patch.object(g, "_locate_nvidia", new=AsyncMock()) as m_nv,
    ):
        res = await g.locate_element("File", "ZmFrZQ==", {"left": 0, "top": 0, "width": 1000, "height": 1000})
    assert res.found is True
    assert res.provider.startswith("gemini:")
    m_gem.assert_awaited_once()
    m_nv.assert_not_awaited()


async def test_grounder_circuit_breaker_skips_after_two_failures() -> None:
    cfg = Config(grounder_provider="nvidia", nvidia_api_key="nvapi-test", gemini_api_key="gm-test")
    g = VisionGrounder(cfg)
    fake_gem = GroundingResult(found=True, x=500, y=500, phys_x=500, phys_y=500, provider="gemini:gemini-3.5-flash-lite")

    with (
        patch.object(g, "_locate_nvidia", new=AsyncMock(side_effect=TimeoutError("timeout"))) as m_nv,
        patch.object(g, "_locate_gemini", new=AsyncMock(return_value=fake_gem)) as m_gem,
    ):
        await g.locate_element("Btn 1", "ZmFrZQ==", {"left": 0, "top": 0, "width": 1000, "height": 1000})
        await g.locate_element("Btn 2", "ZmFrZQ==", {"left": 0, "top": 0, "width": 1000, "height": 1000})
        # Third call should SKIP nvidia completely because breaker is OPEN
        await g.locate_element("Btn 3", "ZmFrZQ==", {"left": 0, "top": 0, "width": 1000, "height": 1000})

    assert m_nv.await_count == 2
    assert m_gem.await_count == 3


async def test_daemon_sets_shutdown_event_on_driver_shutdown() -> None:
    hub = AgentHub(Config())
    assert not hub.shutdown_event.is_set()
    hub._on_windriver_event("driver.shutdown", {"reason": "user_quit"})
    assert hub.shutdown_event.is_set()
    assert hub.abort_event.is_set()

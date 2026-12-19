import asyncio
from unittest.mock import AsyncMock, MagicMock

from brain.router import LocalRouter
from config import Config
from daemon import AgentHub


async def test_review_approve_cancel_esc_and_timeout() -> None:
    hub = AgentHub(Config(), cli_confirm_fallback=False)
    hub.windriver = MagicMock()
    hub.windriver.is_connected = True
    hub.windriver.ui_hide_review = AsyncMock()
    hub.windriver.ui_set_state = AsyncMock()

    # 1. Approve
    async def show_and_approve(review_id, summary, detail, tier=2):
        asyncio.get_running_loop().call_soon(
            hub._on_windriver_event,
            "ui.review_decision",
            {"review_id": review_id, "approved": True},
        )
        return {"shown": True, "review_id": review_id}

    hub.windriver.ui_show_review = AsyncMock(side_effect=show_and_approve)
    assert await hub.request_review("Allow action?", "detail") is True

    # 2. Cancel
    async def show_and_cancel(review_id, summary, detail, tier=2):
        asyncio.get_running_loop().call_soon(
            hub._on_windriver_event,
            "ui.review_decision",
            {"review_id": review_id, "approved": False},
        )
        return {"shown": True, "review_id": review_id}

    hub.windriver.ui_show_review = AsyncMock(side_effect=show_and_cancel)
    assert await hub.request_review("Allow action?", "detail") is False

    # 3. Esc / user.abort cancels pending review immediately
    async def show_and_esc(review_id, summary, detail, tier=2):
        asyncio.get_running_loop().call_soon(
            hub._on_windriver_event,
            "user.abort",
            {"source": "hotkey_escape"},
        )
        return {"shown": True, "review_id": review_id}

    hub.windriver.ui_show_review = AsyncMock(side_effect=show_and_esc)
    assert await hub.request_review("Allow action?", "detail") is False

    # 4. Graceful timeout (no unhandled exception)
    hub.windriver.ui_show_review = AsyncMock(return_value={"shown": True, "review_id": "rev_timeout"})
    assert await hub.request_review("Allow action?", "detail", timeout_s=0.05) is False
    hub.windriver.ui_hide_review.assert_awaited()


def test_gear0_cli_aliases_and_path_routing() -> None:
    r = LocalRouter(Config())
    for alias in ("wt", "cmd", "powershell", "taskmgr"):
        route = r.route(f"open {alias}")
        assert route is not None
        assert route.tool == "app_launch_or_focus"
        assert route.args["query"].lower() == alias

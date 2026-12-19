import asyncio
from unittest.mock import AsyncMock, MagicMock

from brain.planner_sm import PlannerStateMachine, SubGoal, TaskPlan
from config import Config
from safety.guardrails import Guardrails


def _make_mocks():
    wd = MagicMock()
    wd.get_foreground = AsyncMock(return_value={"hwnd": 100, "title": "Notepad", "process": "Notepad"})
    wd.list_windows = AsyncMock(return_value=[{"hwnd": 100, "title": "Notepad", "process": "Notepad"}])
    wd.launch_or_focus = AsyncMock(return_value={"status": "focused", "hwnd": 100, "title": "Notepad"})
    wd.screen_wait_settle = AsyncMock(return_value={"changed": True, "frames_seen": 2, "elapsed_ms": 120, "backend": "dxgi"})
    wd.uia_snapshot = AsyncMock(
        return_value={
            "snapshot_id": "uia_1",
            "hwnd": 100,
            "controls": [{"ref": 1, "type": "Edit", "name": "Text editor", "automation_id": ""}],
        }
    )
    wd.uia_act = AsyncMock(return_value={"ok": True, "status": "value_set", "method_used": "ValuePattern"})

    br = MagicMock()
    br.is_connected = False
    br.list_tabs = AsyncMock(return_value=[])
    return wd, br


async def test_planner_happy_path() -> None:
    wd, br = _make_mocks()
    plan = TaskPlan(
        goal="Open Notepad and write hello",
        sub_goals=[
            SubGoal(
                id="s1",
                description="Focus Notepad",
                target_app="Notepad",
                preferred_rung="os",
                action_type="app_launch_or_focus",
                target_query="Notepad",
                success_criteria="Notepad window focused",
            ),
            SubGoal(
                id="s2",
                description="Write hello",
                target_app="Notepad",
                preferred_rung="uia",
                action_type="uia_set_value",
                target_query="Text editor",
                text="hello",
                success_criteria="Editor contains hello",
            ),
        ],
    )
    sm = PlannerStateMachine(Config(), wd, br, Guardrails(Config()), plan_fn=AsyncMock(return_value=plan))
    outcome = await sm.run("Open Notepad and write hello")
    assert outcome.status == "completed"
    assert outcome.completed_steps == 2
    assert wd.screen_wait_settle.await_count >= 1


async def test_planner_stale_element_recovery() -> None:
    wd, br = _make_mocks()
    wd.uia_act = AsyncMock(
        side_effect=[
            {"ok": False, "error": "ELEMENT_STALE_OR_MOVED"},
            {"ok": True, "status": "value_set", "method_used": "ValuePattern"},
        ]
    )
    plan = TaskPlan(
        goal="Type in editor",
        sub_goals=[
            SubGoal(
                id="s1",
                description="Type hi",
                target_app="Notepad",
                preferred_rung="uia",
                action_type="uia_set_value",
                target_query="Text editor",
                text="hi",
                success_criteria="Typed",
            )
        ],
    )
    sm = PlannerStateMachine(Config(), wd, br, Guardrails(Config()), plan_fn=AsyncMock(return_value=plan))
    outcome = await sm.run("Type in editor")
    assert outcome.status == "completed"
    assert wd.uia_snapshot.await_count == 2
    assert wd.uia_act.await_count == 2


async def test_planner_tier2_review_denied_and_approved() -> None:
    wd, br = _make_mocks()
    plan = TaskPlan(
        goal="Send WhatsApp message",
        sub_goals=[
            SubGoal(
                id="s1",
                description="Send message",
                target_app="web.whatsapp.com",
                preferred_rung="uia",
                action_type="uia_set_value",
                target_query="Message box",
                text="Hello",
                enter=True,
                success_criteria="Message sent",
            )
        ],
    )

    # Denied
    sm_deny = PlannerStateMachine(
        Config(),
        wd,
        br,
        Guardrails(Config()),
        plan_fn=AsyncMock(return_value=plan),
        confirm_cb=AsyncMock(return_value=False),
    )
    denied = await sm_deny.run("Send WhatsApp message")
    assert denied.status == "aborted"
    assert denied.failure_reason == "USER_CANCELLED"

    # Approved
    sm_ok = PlannerStateMachine(
        Config(),
        wd,
        br,
        Guardrails(Config()),
        plan_fn=AsyncMock(return_value=plan),
        confirm_cb=AsyncMock(return_value=True),
    )
    approved = await sm_ok.run("Send WhatsApp message")
    assert approved.status == "completed"


async def test_planner_abort_event_cancels_immediately() -> None:
    wd, br = _make_mocks()
    abort = asyncio.Event()
    abort.set()
    plan = TaskPlan(
        goal="Long task",
        sub_goals=[
            SubGoal(
                id="s1",
                description="Open Notepad",
                target_app="Notepad",
                preferred_rung="os",
                action_type="app_launch_or_focus",
                target_query="Notepad",
                success_criteria="Open",
            )
        ],
    )
    sm = PlannerStateMachine(Config(), wd, br, Guardrails(Config()), plan_fn=AsyncMock(return_value=plan))
    outcome = await sm.run("Long task", abort_event=abort)
    assert outcome.status == "aborted"
    assert outcome.failure_reason == "USER_ABORT"
    wd.launch_or_focus.assert_not_awaited()

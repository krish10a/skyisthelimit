import asyncio
from unittest.mock import AsyncMock, MagicMock

from brain.grounder import GroundingResult
from brain.planner_sm import PlannerStateMachine, SubGoal, TaskPlan
from config import Config
from safety.guardrails import ActionTier, Guardrails


def _make_m3_mocks():
    wd = MagicMock()
    wd.get_foreground = AsyncMock(return_value={"hwnd": 100, "title": "CanvasApp", "process": "CanvasApp"})
    wd.list_windows = AsyncMock(return_value=[{"hwnd": 100, "title": "CanvasApp", "process": "CanvasApp"}])
    wd.screen_wait_settle = AsyncMock(return_value={"changed": True, "frames_seen": 1, "elapsed_ms": 80, "backend": "gdi_fallback"})
    wd.input_set_watch_mode = AsyncMock(return_value={"watch_mode": True})
    wd.overlay_show_target = AsyncMock(return_value={"ok": True})
    wd.overlay_clear = AsyncMock(return_value={"ok": True})
    wd.input_click_phys = AsyncMock(return_value={"ok": True, "phys_x": 640, "phys_y": 360})
    wd.input_type_text = AsyncMock(return_value={"ok": True})
    wd.screen_capture_state = AsyncMock(
        return_value={
            "hwnd": 100,
            "redacted": False,
            "capture_rect": {"left": 0, "top": 0, "width": 1280, "height": 720},
            "jpeg_b64": "ZmFrZQ==",
        }
    )
    # UIA misses control -> forces escalation
    wd.uia_snapshot = AsyncMock(return_value={"snapshot_id": "uia_1", "hwnd": 100, "controls": []})

    br = MagicMock()
    br.is_connected = False
    br.list_tabs = AsyncMock(return_value=[])
    return wd, br


async def test_escalation_uia_to_ocr_rung_2_5() -> None:
    wd, br = _make_m3_mocks()
    wd.ocr_find_text = AsyncMock(
        return_value={"ok": True, "matches": [{"text": "Export", "score": 1.0, "cx": 640, "cy": 360}]}
    )
    plan = TaskPlan(
        goal="Click Export",
        sub_goals=[
            SubGoal(
                id="s1",
                description="Click Export button",
                target_app="CanvasApp",
                preferred_rung="uia",
                action_type="uia_invoke",
                target_query="Export",
                success_criteria="Exported",
            )
        ],
    )
    sm = PlannerStateMachine(Config(), wd, br, Guardrails(Config()), plan_fn=AsyncMock(return_value=plan))
    outcome = await sm.run("Click Export")
    assert outcome.status == "completed"
    wd.ocr_find_text.assert_awaited_once_with("Export")
    wd.overlay_show_target.assert_awaited_once()
    wd.input_click_phys.assert_awaited_once_with(640, 360, show_reticle=False)
    # Watch mode toggled on then cleaned up off + overlay cleared
    assert wd.input_set_watch_mode.await_args_list[0].args == (True,)
    assert wd.input_set_watch_mode.await_args_list[-1].args == (False,)
    wd.overlay_clear.assert_awaited()


async def test_escalation_uia_to_ocr_to_vision_rung_3() -> None:
    wd, br = _make_m3_mocks()
    wd.ocr_find_text = AsyncMock(return_value={"ok": True, "matches": []})
    grounder = MagicMock()
    grounder.locate_element = AsyncMock(
        return_value=GroundingResult(found=True, x=500, y=500, phys_x=640, phys_y=360, label="Gear Icon", provider="test")
    )
    plan = TaskPlan(
        goal="Click unlabeled Gear Icon",
        sub_goals=[
            SubGoal(
                id="s1",
                description="Click gear icon",
                target_app="CanvasApp",
                preferred_rung="uia",
                action_type="uia_invoke",
                target_query="Gear Icon",
                success_criteria="Settings opened",
            )
        ],
    )
    sm = PlannerStateMachine(
        Config(),
        wd,
        br,
        Guardrails(Config()),
        grounder=grounder,
        plan_fn=AsyncMock(return_value=plan),
    )
    outcome = await sm.run("Click unlabeled Gear Icon")
    assert outcome.status == "completed"
    wd.ocr_find_text.assert_awaited_once()
    grounder.locate_element.assert_awaited_once()
    wd.input_click_phys.assert_awaited_once()


async def test_user_interrupt_cancels_mid_task() -> None:
    wd, br = _make_m3_mocks()
    abort = asyncio.Event()

    async def trigger_interrupt(_):
        abort.set()
        return {"ok": True, "matches": [{"text": "Step1", "score": 1.0, "cx": 100, "cy": 100}]}

    wd.ocr_find_text = AsyncMock(side_effect=trigger_interrupt)
    plan = TaskPlan(
        goal="Two step task",
        sub_goals=[
            SubGoal(
                id="s1",
                description="Step 1",
                target_app="CanvasApp",
                preferred_rung="uia",
                action_type="uia_invoke",
                target_query="Step1",
                success_criteria="Done 1",
            ),
            SubGoal(
                id="s2",
                description="Step 2",
                target_app="CanvasApp",
                preferred_rung="uia",
                action_type="uia_invoke",
                target_query="Step2",
                success_criteria="Done 2",
            ),
        ],
    )
    sm = PlannerStateMachine(Config(), wd, br, Guardrails(Config()), plan_fn=AsyncMock(return_value=plan))
    outcome = await sm.run("Two step task", abort_event=abort)
    assert outcome.status == "aborted"
    assert outcome.completed_steps == 1
    assert wd.ocr_find_text.await_count == 1


def test_guardrails_tier2_on_vision_click_send_button() -> None:
    g = Guardrails(Config())
    d = g.classify("vision_click", {"target": "Send button"})
    assert d.tier == ActionTier.TIER_2_CONFIRM
    d_safe = g.classify("vision_click", {"target": "Settings gear icon"})
    assert d_safe.tier == ActionTier.TIER_1_ALLOW

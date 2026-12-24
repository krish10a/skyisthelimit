from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Any, Awaitable, Callable, Literal

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from config import Config
from ipc.browser_server import BrowserBridgeServer
from ipc.windriver_client import WinDriverClient
from llm.provider_router import ProviderRouter
from memory.procedural_store import ProceduralStore
from planner.assessor import Assessor
from safety.guardrails import ActionTier, Guardrails
from skills.skill_loader import match_skill
from telemetry import trace_event

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[str], Awaitable[None]]
ConfirmCallback = Callable[[str, str], Awaitable[bool]]


class SubGoal(BaseModel):
    id: str = Field(description="Short step ID, e.g. s1, s2.")
    description: str = Field(description="Clear single-step action description.")
    target_app: str = Field(description="Target Windows app name or URL domain.")
    preferred_rung: Literal["os", "browser", "uia"] = Field(
        description="Lowest deterministic rung: 'os', 'browser', or 'uia'."
    )
    action_type: Literal[
        "app_launch_or_focus",
        "browser_open_tab",
        "browser_type_submit",
        "uia_set_value",
        "uia_invoke",
    ] = Field(description="Action primitive for this sub-goal.")
    target_query: str = Field(default="", description="App name, URL, or control name/automation_id hint.")
    text: str = Field(default="", description="Optional text to type or set.")
    enter: bool = Field(default=False, description="Whether to submit after typing.")
    success_criteria: str = Field(description="Observable condition confirming completion.")


class TaskPlan(BaseModel):
    goal: str
    sub_goals: list[SubGoal] = Field(max_length=8)


class VerifyResult(BaseModel):
    passed: bool
    reason: str


class TaskOutcome(BaseModel):
    status: Literal["completed", "aborted", "failed"]
    completed_steps: int
    total_steps: int
    actions_taken: int
    failure_reason: str | None = None
    summary: str
    elapsed_ms: float = 0.0


def build_planner_client(config: Config) -> genai.Client:
    if not config.gemini_api_key:
        raise ValueError("GEMINI_API_KEY is missing. Set it in .env to run Gear 2 Planner.")
    return genai.Client(api_key=config.gemini_api_key)


class PlannerStateMachine:
    """
    Gear 2 UFO²-inspired deterministic state machine:
      PLAN -> ACT -> WAIT_UI_SETTLE -> VERIFY -> RECOVER
    Triggered ONLY for complex multi-step tasks.
    """

    MAX_RETRIES_PER_STEP = 2
    MAX_TOTAL_ACTIONS = 15

    def __init__(
        self,
        config: Config,
        windriver: WinDriverClient,
        browser: BrowserBridgeServer,
        guardrails: Guardrails,
        *,
        on_progress: ProgressCallback | None = None,
        confirm_cb: ConfirmCallback | None = None,
        grounder: Any | None = None,
        plan_fn: Callable[[str, dict[str, Any]], Awaitable[TaskPlan]] | None = None,
        verify_fn: Callable[[SubGoal, dict[str, Any]], Awaitable[VerifyResult]] | None = None,
    ) -> None:
        self.config = config
        self.windriver = windriver
        self.browser = browser
        self.guardrails = guardrails
        self.on_progress = on_progress
        self.confirm_cb = confirm_cb
        self.grounder = grounder
        self._custom_plan_fn = plan_fn
        self._custom_verify_fn = verify_fn
        self._client: genai.Client | None = None
        self.provider_router = ProviderRouter()
        self.memory = ProceduralStore()
        self.assessor = Assessor()

    def build_task_context(self, goal: str, app_name: str = "") -> str:
        parts: list[str] = []
        skill = match_skill(goal)
        if skill is not None:
            parts.append(f"[Skill: {skill.name}] {skill.body}")
        if app_name:
            recipes = self.memory.get_recipes(app_name)
            if recipes:
                parts.append(f"[Recipes for {app_name}] " + "; ".join(r["hint"] for r in recipes[:3]))
        active_provider = self.provider_router.get_active_provider()
        if active_provider is not None:
            parts.append(f"[Provider: {active_provider.name}]")
        return "\n".join(parts)

    def assess_completion(self, goal: str, trace_events: list[dict[str, Any]], final_obs: dict[str, Any] | None = None) -> Any:
        return self.assessor.verify(goal, trace_events, final_obs)

    async def execute_speculative_batch(
        self,
        actions: list[dict[str, Any]],
        *,
        expected_state_id: str = "",
        executor: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        """Execute up to 4 sequential low-risk actions; abort on STALE_STATE/error; wait_settled once."""
        results: list[dict[str, Any]] = []
        aborted_reason: str | None = None
        for act in actions[:4]:
            tool = str(act.get("tool") or "")
            args = dict(act.get("args") or {})
            if expected_state_id and "expected_state_id" not in args:
                args["expected_state_id"] = expected_state_id
            trace_event("planner", "in_flight", data={"tool": tool, "state_id": expected_state_id})
            try:
                res = await executor(tool, args) if executor else {"ok": True}
            except Exception as exc:
                trace_event("planner", "uncertain", level="WARN", data={"tool": tool, "error": str(exc)[:160]})
                reconcile = None
                try:
                    reconcile = await self.windriver.state_get()
                except Exception:
                    pass
                results.append({"ok": False, "error": str(exc), "reconciled_state": reconcile})
                aborted_reason = "TRANSPORT_UNCERTAIN"
                break
            results.append(res)
            if not res.get("ok") or res.get("error") == "STALE_STATE":
                aborted_reason = str(res.get("error") or "STEP_FAILED")
                break
        try:
            await self.windriver.capture_wait_settled()
        except Exception:
            pass
        return {"ok": aborted_reason is None, "aborted_reason": aborted_reason, "results": results}

    async def _emit_progress(self, text: str) -> None:
        if self.on_progress:
            try:
                await self.on_progress(text)
            except Exception as exc:
                logger.warning("Progress callback error: %s", exc)

    async def _get_os_context(self) -> dict[str, Any]:
        ctx: dict[str, Any] = {}
        try:
            ctx["foreground"] = await self.windriver.get_foreground()
        except Exception as exc:
            ctx["foreground_error"] = str(exc)
        try:
            ctx["windows"] = await self.windriver.list_windows()
        except Exception:
            ctx["windows"] = []
        if self.browser.is_connected:
            try:
                ctx["tabs"] = await self.browser.list_tabs()
            except Exception:
                ctx["tabs"] = []
        else:
            ctx["tabs"] = []
        return ctx

    async def _default_plan(self, goal: str, context: dict[str, Any]) -> TaskPlan:
        if self._client is None:
            self._client = build_planner_client(self.config)
        prompt = (
            "Create a concise Windows desktop automation plan (max 8 sub-goals) using the lowest "
            "deterministic rung ('os' for app launch/focus, 'browser' for web tabs/DOM, 'uia' for native controls).\n\n"
            f"GOAL: {goal}\n"
            f"CURRENT_CONTEXT: {json.dumps(context, default=str)[:3000]}"
        )
        t0 = time.perf_counter()
        resp = await asyncio.wait_for(
            self._client.aio.models.generate_content(
                model=self.config.gemini_planner_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=TaskPlan,
                    max_output_tokens=1024,
                ),
            ),
            timeout=15.0,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000
        um = getattr(resp, "usage_metadata", None)
        thoughts = getattr(um, "thoughts_token_count", None) if um else None
        logger.info("Gear 2 PLAN model=%s elapsed_ms=%.0f thoughts=%s", self.config.gemini_planner_model, elapsed_ms, thoughts)
        if not resp.text:
            raise RuntimeError("Planner returned empty response.")
        return TaskPlan.model_validate_json(resp.text)

    async def _default_verify(self, step: SubGoal, state: dict[str, Any]) -> VerifyResult:
        if self._client is None:
            self._client = build_planner_client(self.config)
        prompt = (
            "Did the following desktop sub-goal succeed based on the observed state?\n"
            f"SUB_GOAL: {step.model_dump_json()}\n"
            f"OBSERVED_STATE: {json.dumps(state, default=str)[:2500]}"
        )
        t0 = time.perf_counter()
        resp = await asyncio.wait_for(
            self._client.aio.models.generate_content(
                model=self.config.gemini_verify_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=VerifyResult,
                    max_output_tokens=256,
                ),
            ),
            timeout=15.0,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000
        um = getattr(resp, "usage_metadata", None)
        thoughts = getattr(um, "thoughts_token_count", None) if um else None
        logger.info("Gear 2 VERIFY model=%s elapsed_ms=%.0f thoughts=%s", self.config.gemini_verify_model, elapsed_ms, thoughts)
        if not resp.text:
            return VerifyResult(passed=False, reason="Empty verifier response")
        return VerifyResult.model_validate_json(resp.text)

    async def _confirm_tier2(self, summary: str, detail: str = "") -> bool:
        if self.confirm_cb is not None:
            return await self.confirm_cb(summary, detail)
        return False

    async def run(
        self,
        goal: str,
        *,
        context_hint: str = "",
        abort_event: asyncio.Event | None = None,
    ) -> TaskOutcome:
        t0 = time.perf_counter()
        abort = abort_event or asyncio.Event()
        actions_taken = 0
        completed = 0
        replanned = False

        await self._emit_progress("Planning…")
        ctx = await self._get_os_context()
        task_ctx = self.build_task_context(goal)
        if task_ctx:
            ctx["task_context"] = task_ctx
        if context_hint:
            ctx["hint"] = context_hint

        plan_fn = self._custom_plan_fn or self._default_plan
        plan = await plan_fn(goal, ctx)
        sub_goals = list(plan.sub_goals[:8])
        total_steps = len(sub_goals)

        try:
            await self.windriver.input_set_watch_mode(True)
        except Exception:
            pass

        try:
            outcome = await self._run_steps_loop(goal, sub_goals, total_steps, abort, t0, plan_fn)
            if len(sub_goals) >= 2 and outcome.status == "completed":
                assessment = self.assess_completion(
                    goal,
                    [{"ok": True, "verified_effect": True}] * max(1, outcome.completed_steps),
                    {"exit_code": 0},
                )
                if assessment.verdict == "passed":
                    self.memory.save_recipe("winskydive", goal[:40], f"Completed {outcome.completed_steps} steps")
            return outcome
        finally:
            try:
                await self.windriver.input_set_watch_mode(False)
            except Exception:
                pass
            try:
                await self.windriver.overlay_clear()
            except Exception:
                pass

    async def _run_steps_loop(
        self,
        goal: str,
        sub_goals: list[SubGoal],
        total_steps: int,
        abort: asyncio.Event,
        t0: float,
        plan_fn: Callable[[str, dict[str, Any]], Awaitable[TaskPlan]],
    ) -> TaskOutcome:
        actions_taken = 0
        completed = 0
        replanned = False

        idx = 0
        while idx < len(sub_goals):
            if abort.is_set():
                return TaskOutcome(
                    status="aborted",
                    completed_steps=completed,
                    total_steps=len(sub_goals),
                    actions_taken=actions_taken,
                    failure_reason="USER_ABORT",
                    summary="Aborted by user (Escape / Cancel).",
                    elapsed_ms=round((time.perf_counter() - t0) * 1000, 1),
                )

            step = sub_goals[idx]
            step_ok = False
            last_error = ""
            allow_focus_type = False

            for attempt in range(self.MAX_RETRIES_PER_STEP + 1):
                if abort.is_set():
                    return TaskOutcome(
                        status="aborted",
                        completed_steps=completed,
                        total_steps=len(sub_goals),
                        actions_taken=actions_taken,
                        failure_reason="USER_ABORT",
                        summary="Aborted by user.",
                        elapsed_ms=round((time.perf_counter() - t0) * 1000, 1),
                    )

                if actions_taken >= self.MAX_TOTAL_ACTIONS:
                    return TaskOutcome(
                        status="failed",
                        completed_steps=completed,
                        total_steps=len(sub_goals),
                        actions_taken=actions_taken,
                        failure_reason="MAX_ACTIONS_EXCEEDED",
                        summary=f"Stopped after reaching max {self.MAX_TOTAL_ACTIONS} actions.",
                        elapsed_ms=round((time.perf_counter() - t0) * 1000, 1),
                    )

                await self._emit_progress(f"Step {idx + 1}/{len(sub_goals)} · {step.description[:44]}")
                actions_taken += 1

                # ACT
                act_res = await self._execute_step(step, allow_focus_type=allow_focus_type)
                if not act_res.get("ok"):
                    last_error = str(act_res.get("error") or "ACT_FAILED")
                    if last_error == "USER_CANCELLED":
                        return TaskOutcome(
                            status="aborted",
                            completed_steps=completed,
                            total_steps=len(sub_goals),
                            actions_taken=actions_taken,
                            failure_reason="USER_CANCELLED",
                            summary=f"Denied by user at step {idx + 1}: {step.description}",
                            elapsed_ms=round((time.perf_counter() - t0) * 1000, 1),
                        )
                    if last_error == "VALUE_PATTERN_UNSUPPORTED" and not allow_focus_type:
                        allow_focus_type = True
                        continue
                    if last_error == "ELEMENT_STALE_OR_MOVED" and attempt < self.MAX_RETRIES_PER_STEP:
                        continue
                    if attempt < self.MAX_RETRIES_PER_STEP:
                        continue
                    break

                # WAIT_UI_SETTLE (for state-mutating OS / UIA actions)
                if step.preferred_rung in ("os", "uia"):
                    try:
                        await self.windriver.screen_wait_settle(timeout_ms=2500, quiet_ms=300, min_change=False)
                    except Exception:
                        pass

                # VERIFY (deterministic check first)
                det_ok, obs = await self._deterministic_verify(step, act_res)
                if det_ok:
                    step_ok = True
                    break

                # Fall back to LLM verifier only when deterministic check is inconclusive.
                if self._custom_verify_fn or self.config.gemini_api_key:
                    verify_fn = self._custom_verify_fn or self._default_verify
                    verdict = await verify_fn(step, obs)
                    if verdict.passed:
                        step_ok = True
                        break
                    last_error = verdict.reason
                else:
                    last_error = "VERIFY_FAILED"

            if step_ok:
                completed += 1
                idx += 1
                continue

            # Retry exhaustion: trigger ONE structured re-plan from current state.
            if not replanned:
                replanned = True
                await self._emit_progress(f"Recovering · Re-planning after: {last_error[:32]}")
                new_ctx = await self._get_os_context()
                new_ctx["failed_step"] = step.model_dump()
                new_ctx["failure_reason"] = last_error
                replan = await plan_fn(goal, new_ctx)
                if replan.sub_goals:
                    sub_goals = list(replan.sub_goals[:8])
                    idx = 0
                    continue

            return TaskOutcome(
                status="failed",
                completed_steps=completed,
                total_steps=len(sub_goals),
                actions_taken=actions_taken,
                failure_reason=last_error or "STEP_FAILED",
                summary=f"Failed at step {idx + 1} ({step.description}): {last_error}",
                elapsed_ms=round((time.perf_counter() - t0) * 1000, 1),
            )

        return TaskOutcome(
            status="completed",
            completed_steps=completed,
            total_steps=total_steps,
            actions_taken=actions_taken,
            summary=f"Completed {completed} step(s) for: {goal}",
            elapsed_ms=round((time.perf_counter() - t0) * 1000, 1),
        )

    async def _execute_step(self, step: SubGoal, *, allow_focus_type: bool = False) -> dict[str, Any]:
        # Guardrail check
        if step.action_type == "app_launch_or_focus":
            decision = self.guardrails.classify("app_launch_or_focus", {"query": step.target_query or step.target_app})
            if decision.tier == ActionTier.TIER_3_BLOCK:
                return {"ok": False, "error": decision.reason}
            res = await self.windriver.launch_or_focus(step.target_query or step.target_app)
            return {"ok": True, "result": res}

        if step.action_type == "browser_open_tab":
            url = step.target_query or step.target_app
            decision = self.guardrails.classify("browser_open_tab", {"url": url})
            if decision.tier == ActionTier.TIER_3_BLOCK:
                return {"ok": False, "error": decision.reason}
            res = await self.browser.open_tab(url=url, wait_for_load=True)
            return {"ok": True, "result": res}

        if step.action_type == "browser_type_submit":
            decision = self.guardrails.classify(
                "browser_act",
                {"action": "type", "text": step.text, "enter": step.enter},
                current_url=step.target_app,
            )
            if decision.tier == ActionTier.TIER_3_BLOCK:
                return {"ok": False, "error": decision.reason}
            if decision.tier == ActionTier.TIER_2_CONFIRM:
                if not await self._confirm_tier2(decision.summary, step.description):
                    return {"ok": False, "error": "USER_CANCELLED"}
            await self.browser.act("wait_ready", timeout_ms=self.config.browser_wait_ready_ms)
            snap = await self.browser.dom_snapshot()
            target = next((el for el in snap.get("elements", []) if el.get("editable")), None)
            if not target:
                return {"ok": False, "error": "NO_EDITABLE_ELEMENT"}
            res = await self.browser.act("type", ref=target["ref"], text=step.text, enter=step.enter)
            return {"ok": True, "result": res}

        if step.action_type in ("uia_set_value", "uia_invoke"):
            decision = self.guardrails.classify(
                "browser_act" if step.enter else "window_focus",
                {"action": "type" if step.action_type == "uia_set_value" else "click", "text": step.text, "enter": step.enter},
                current_url=step.target_app,
                target_label=step.target_query,
            )
            if decision.tier == ActionTier.TIER_2_CONFIRM:
                if not await self._confirm_tier2(f"{step.description}", f"App: {step.target_app} | Target: {step.target_query}"):
                    return {"ok": False, "error": "USER_CANCELLED"}

            snap = await self.windriver.uia_snapshot()
            controls = snap.get("controls", [])
            hint = (step.target_query or "").lower()
            target = None
            if hint:
                target = next(
                    (
                        c for c in controls
                        if hint in str(c.get("name", "")).lower()
                        or hint in str(c.get("automation_id", "")).lower()
                    ),
                    None,
                )
            if target is None and step.action_type == "uia_set_value":
                target = next((c for c in controls if c.get("type") in ("Edit", "Document")), None)
            if target is None:
                # Escalate: Rung 2 UIA miss -> Rung 2.5 WinRT OCR -> Rung 3 Vision Grounder
                hint_label = step.target_query or step.description
                ocr_res = await self._escalate_ocr_and_click(hint_label)
                if ocr_res.get("ok"):
                    if step.action_type == "uia_set_value" and step.text:
                        await self.windriver.input_type_text(step.text, enter=step.enter)
                    return ocr_res

                vis_res = await self._escalate_vision_and_click(hint_label)
                if vis_res.get("ok"):
                    if step.action_type == "uia_set_value" and step.text:
                        await self.windriver.input_type_text(step.text, enter=step.enter)
                    return vis_res

                return {"ok": False, "error": vis_res.get("error") or "UIA_CONTROL_NOT_FOUND"}

            res = await self.windriver.uia_act(
                snapshot_id=snap["snapshot_id"],
                ref=int(target["ref"]),
                action="set_value" if step.action_type == "uia_set_value" else "invoke",
                text=step.text if step.action_type == "uia_set_value" else None,
                enter=step.enter,
                allow_focus_type=allow_focus_type,
            )
            if not res.get("ok"):
                return {"ok": False, "error": res.get("error") or "UIA_ACT_FAILED", "result": res}
            return {"ok": True, "result": res}

        return {"ok": False, "error": f"UNSUPPORTED_ACTION_TYPE: {step.action_type}"}

    async def _escalate_ocr_and_click(self, query: str) -> dict[str, Any]:
        if not query:
            return {"ok": False, "error": "OCR_EMPTY_QUERY"}
        try:
            res = await self.windriver.ocr_find_text(query)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        if not res.get("ok") or not res.get("matches"):
            return {"ok": False, "error": res.get("error") or "OCR_NO_MATCH"}

        top = res["matches"][0]
        cx, cy = int(top["cx"]), int(top["cy"])
        await self.windriver.overlay_show_target(cx, cy, label=str(top.get("text", query))[:24])
        click_res = await self.windriver.input_click_phys(cx, cy, show_reticle=False)
        return {"ok": bool(click_res.get("ok")), "rung": "ocr_2.5", "match": top, "result": click_res}

    async def _escalate_vision_and_click(self, description: str) -> dict[str, Any]:
        if self.grounder is None:
            return {"ok": False, "error": "VISION_GROUNDER_UNCONFIGURED"}
        try:
            cap = await self.windriver.screen_capture_state(include_image=True)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        if cap.get("redacted"):
            return {"ok": False, "error": "BLOCKED_PRIVACY_WINDOW"}

        grounded = await self.grounder.locate_element(
            description,
            cap.get("jpeg_b64"),
            cap.get("capture_rect") or {},
            redacted=bool(cap.get("redacted")),
        )
        if not grounded.found:
            return {"ok": False, "error": grounded.reason or "VISION_NOT_FOUND"}

        await self.windriver.overlay_show_target(grounded.phys_x, grounded.phys_y, label=grounded.label or description[:24])
        click_res = await self.windriver.input_click_phys(
            grounded.phys_x,
            grounded.phys_y,
            expected_hwnd=cap.get("hwnd") or None,
            show_reticle=False,
        )
        return {"ok": bool(click_res.get("ok")), "rung": "vision_3", "grounding": grounded.model_dump(), "result": click_res}

    async def _deterministic_verify(self, step: SubGoal, act_res: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        if step.action_type == "app_launch_or_focus":
            res = act_res.get("result") or {}
            hwnd = res.get("hwnd", 0)
            if hwnd:
                return True, {"hwnd": hwnd, "status": res.get("status")}
            fg = await self.windriver.get_foreground()
            if fg and step.target_app.lower() in (str(fg.get("title", "")) + " " + str(fg.get("process", ""))).lower():
                return True, {"foreground": fg}
            return False, {"foreground": fg}

        if step.action_type == "browser_open_tab":
            res = act_res.get("result") or {}
            return bool(res.get("loaded", True)), res

        if step.action_type in ("browser_type_submit", "uia_set_value", "uia_invoke"):
            res = act_res.get("result") or {}
            if act_res.get("ok"):
                return True, res
            return False, res

        return False, act_res

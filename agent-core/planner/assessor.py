from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class AssessmentResult:
    verdict: str  # passed | incomplete | failed
    reason: str
    missing_evidence: list[str] = field(default_factory=list)
    deterministic: bool = True


class Assessor:
    """
    NOCA evidence-gated completion assessor for multi-step Gear 2 runs.
    Uses deterministic objective checks first (0 extra LLM calls).
    """

    def verify(
        self,
        goal: str,
        trace_events: list[dict[str, Any]],
        final_observation: dict[str, Any] | None = None,
    ) -> AssessmentResult:
        obs = final_observation or {}
        missing: list[str] = []

        if not trace_events:
            return AssessmentResult(
                verdict="incomplete",
                reason="No tool execution events recorded.",
                missing_evidence=["at_least_one_action"],
            )

        # Check for unrecovered tool failures
        failed_steps = [e for e in trace_events if e.get("ok") is False]
        if failed_steps:
            last_err = str(failed_steps[-1].get("error") or "tool_error")
            return AssessmentResult(
                verdict="failed",
                reason=f"Last failed step error: {last_err}",
                missing_evidence=["recover_failed_step"],
            )

        # Check shell exit code if present
        if "exit_code" in obs and obs["exit_code"] not in (0, None):
            return AssessmentResult(
                verdict="failed",
                reason=f"Shell command exited with code {obs['exit_code']}",
                missing_evidence=["exit_code_zero"],
            )

        # Check expected file creation/existence if specified
        expected_files = obs.get("expected_files") or []
        for fpath in expected_files:
            if not Path(str(fpath)).exists():
                missing.append(f"file_exists:{fpath}")

        # Check UI verified_effect if last event was a UI mutator
        last_ev = trace_events[-1]
        if last_ev.get("verified_effect") is False:
            missing.append("ui_verified_effect")

        # Check close status if specified
        if obs.get("app_close_status") and obs["app_close_status"] not in ("closed", "not_found", "not_running"):
            missing.append(f"app_closed:{obs['app_close_status']}")

        if missing:
            return AssessmentResult(
                verdict="incomplete",
                reason="Objective evidence missing before claiming completion.",
                missing_evidence=missing,
            )

        return AssessmentResult(
            verdict="passed",
            reason=f"Verified objective evidence for {len(trace_events)} step(s).",
            missing_evidence=[],
        )

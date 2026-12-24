# Safety & Verification Pipeline

**Sky is the Limit** enforces five concrete runtime controls without claiming guarantees beyond what the code implements.

| # | Control | Implementation | What It Prevents |
| --- | --- | --- | --- |
| 1 | **Summon Context** | `context.summon_snapshot` (`WsServer.cs`, `daemon.py`) | Captures active app/title + non-redacted selection with zero clipboard mutation; returns `redacted: true` for blocked/password windows. |
| 2 | **`state_id` Freshness Guard** | `StateId.cs`, `CheckExpectedStateId()` (`WsServer.cs`) | Hashes `hwnd \| window_rect \| dpi \| uia_root_sig`. Returns `STALE_STATE` if the target window changed before a guarded mutating action executes. |
| 3 | **Exact-Call Approval Token** | `Guardrails` (`agent-core/safety/guardrails.py`) | Single-use `SHA-256(tool_name \| canonical_json(args) \| state_id)` token for Tier-2 actions; invalidated immediately if args mutate or `state_id` drifts. |
| 4 | **`in_flight` Reconciliation** | `PlannerStateMachine.execute_speculative_batch()` | Logs `in_flight` before dispatch; on transport errors (`1008`/timeout), logs `uncertain` and performs a read-only `state_get()` check instead of blind replay. |
| 5 | **Evidence-Gated Assessor** | `Assessor.verify()` (`agent-core/planner/assessor.py`) | Objective checks (exit codes, file existence, `verified_effect`) before multi-step completion is accepted. |

## Action Tiers

- **Tier 1 (Auto-allow):** Read/list/focus, media/volume, graceful `app_close(force=false)` (with unsaved-changes dialog guard), AI-assistant prompt submit safelist.
- **Tier 2 (Inline Review Card):** Shell execution (except tiny read-only allowlist), `clipboard_set`, `app_close(force=true)`, messaging sends, destructive UIA labels (`send`, `delete`, `pay`, `submit`, `erase`, etc.).
- **Tier 3 (Hard-blocked):** Password managers, banking/credential domains, `chrome://`/`edge://` pages, destructive shell patterns (`Format-Volume`, `Clear-Disk`, `bcdedit`, `reg delete HKLM`, `irm ... | iex`).
- **Human Interrupts:** Low-level `WH_MOUSE_LL`/`WH_KEYBOARD_LL` hooks (ignoring synthetic `0x41474E54` input) + double-`Esc` kill switch.

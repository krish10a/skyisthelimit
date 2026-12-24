from __future__ import annotations

import asyncio
import base64
import logging
import time
from typing import Any, Awaitable, Callable

from google.genai import types

from brain import sys_tools
from browser.headless_worker import browser_bg_fetch
from config import Config
from ipc.browser_server import BrowserBridgeError, BrowserBridgeServer
from ipc.windriver_client import RpcError, WinDriverClient
from safety.guardrails import ActionTier, Guardrails
from sys_tools.native_fastpaths import fs_batch_summary, office_read_write, win_settings_open
from sys_tools.persistent_shell import PersistentShell
from telemetry import trace_event

logger = logging.getLogger(__name__)

ConfirmCallback = Callable[[str], Awaitable[bool]]
FrameCallback = Callable[[bytes], Awaitable[None]]

_MUTATING_UI_TOOLS = frozenset({
    "app_launch_or_focus",
    "uia_act",
    "input_click_phys",
    "input_click_norm",
    "vision_click",
    "input_type_text",
    "input_key_combo",
    "browser_act",
})


def build_function_declarations(mcp_bridge: Any | None = None) -> list[types.FunctionDeclaration]:
    """Build Gemini Live API FunctionDeclarations with NON_BLOCKING behavior."""
    decls = [
        types.FunctionDeclaration(
            name="app_launch_or_focus",
            description=(
                "Find and launch or focus an installed Windows Win32 or UWP/MSIX app "
                "(e.g., WhatsApp, VS Code, Chrome, Notepad, Calculator, Teams). "
                "Focuses existing open window if already running."
            ),
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "query": types.Schema(
                        type=types.Type.STRING,
                        description="App name or alias to launch or focus (e.g., 'WhatsApp', 'vscode').",
                    )
                },
                required=["query"],
            ),
        ),
        types.FunctionDeclaration(
            name="window_list",
            description="List all visible, non-cloaked top-level Windows desktop windows.",
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        types.FunctionDeclaration(
            name="window_focus",
            description="Restore and bring an open Windows window to the foreground by hwnd or query.",
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "hwnd": types.Schema(type=types.Type.INTEGER, description="Window handle if known."),
                    "query": types.Schema(type=types.Type.STRING, description="Window title or process name."),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="app_close",
            description=(
                "Reliably close a Windows desktop or UWP app (or the 'active' foreground window) using a "
                "verified 3-stage pipeline (WM_CLOSE -> unsaved-changes dialog guard -> real UWP child PID close). "
                "ALWAYS prefer this over Alt+F4 or clicking the X button."
            ),
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "query": types.Schema(
                        type=types.Type.STRING,
                        description="App name/alias (e.g. 'WhatsApp', 'Notepad', 'Chrome') or 'active' for foreground window.",
                    ),
                    "force": types.Schema(
                        type=types.Type.BOOLEAN,
                        description="If true, force-close even if unsaved-changes dialog appears (triggers Tier 2 review). Default false.",
                    ),
                },
                required=["query"],
            ),
        ),
        types.FunctionDeclaration(
            name="window_close",
            description="Close a specific top-level window by hwnd (or foreground window if omitted).",
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "hwnd": types.Schema(type=types.Type.INTEGER, description="Target window handle."),
                    "force": types.Schema(type=types.Type.BOOLEAN, description="Force close if true (default false)."),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="browser_list_tabs",
            description="List all open tabs across the user's connected Chrome/Edge browser.",
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        types.FunctionDeclaration(
            name="browser_open_tab",
            description=(
                "Open a URL in a browser tab, focus the browser window, and wait for page load completion. "
                "Use https://gemini.google.com/app for Gemini."
            ),
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "url": types.Schema(type=types.Type.STRING, description="Full URL to open."),
                    "active": types.Schema(type=types.Type.BOOLEAN, description="Activate tab (default true)."),
                    "reuse_if_open": types.Schema(
                        type=types.Type.BOOLEAN,
                        description="Reuse existing tab on same host if true (default false).",
                    ),
                    "wait_for_load": types.Schema(
                        type=types.Type.BOOLEAN,
                        description="Wait until tab status is complete (default true).",
                    ),
                },
                required=["url"],
            ),
        ),
        types.FunctionDeclaration(
            name="browser_focus_tab",
            description="Focus an open browser tab by tab_id or title/URL substring query.",
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "tab_id": types.Schema(type=types.Type.INTEGER, description="Chrome tab ID."),
                    "query": types.Schema(type=types.Type.STRING, description="Title or URL substring."),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="browser_wait_ready",
            description=(
                "Wait until an SPA page (such as gemini.google.com) finishes hydrating an interactive "
                "textbox or CSS selector. Always call after browser_open_tab on SPAs before taking a snapshot."
            ),
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "tab_id": types.Schema(type=types.Type.INTEGER, description="Target tab ID (optional)."),
                    "selector": types.Schema(type=types.Type.STRING, description="Optional CSS selector."),
                    "timeout_ms": types.Schema(type=types.Type.INTEGER, description="Timeout in ms (default 8000)."),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="browser_dom_snapshot",
            description=(
                "Capture a compact snapshot of visible interactive DOM elements (including open Shadow DOM) "
                "with sequential integer refs (#1, #2, ...) for use with browser_act."
            ),
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "tab_id": types.Schema(type=types.Type.INTEGER, description="Target tab ID (optional)."),
                    "max_elements": types.Schema(type=types.Type.INTEGER, description="Max elements (default 120)."),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="browser_act",
            description=(
                "Act on a DOM element using its ref from the latest browser_dom_snapshot (or CSS selector). "
                "Supports rich editors (contenteditable/Quill) on Gemini, ChatGPT, Slack, WhatsApp Web. "
                "Set enter=true to submit immediately after typing."
            ),
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "tab_id": types.Schema(type=types.Type.INTEGER, description="Target tab ID (optional)."),
                    "ref": types.Schema(type=types.Type.INTEGER, description="Element ref from browser_dom_snapshot."),
                    "selector": types.Schema(type=types.Type.STRING, description="Optional CSS selector fallback."),
                    "action": types.Schema(
                        type=types.Type.STRING,
                        description="One of: click, type, press_enter, wait_ready",
                    ),
                    "text": types.Schema(type=types.Type.STRING, description="Text to type when action='type'."),
                    "enter": types.Schema(type=types.Type.BOOLEAN, description="Submit after typing (default false)."),
                    "timeout_ms": types.Schema(type=types.Type.INTEGER, description="Timeout for wait_ready."),
                },
                required=["action"],
            ),
        ),
        # Milestone 2: Native UIA3, DXGI Screen Settle, and Gear 2 Delegation
        types.FunctionDeclaration(
            name="uia_snapshot",
            description=(
                "Take a bounded native Windows UI Automation (UIA3) snapshot of the foreground or specified "
                "window, returning interactive controls with sequential integer refs for uia_act."
            ),
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "hwnd": types.Schema(type=types.Type.INTEGER, description="Optional window handle."),
                    "max_nodes": types.Schema(type=types.Type.INTEGER, description="Max BFS nodes (default 300)."),
                    "timeout_ms": types.Schema(type=types.Type.INTEGER, description="Timeout ms (default 350)."),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="uia_act",
            description=(
                "Execute a non-hijacking UIA3 action on a control ref from uia_snapshot "
                "(invoke, toggle, select, focus, set_value). Returns ELEMENT_STALE_OR_MOVED if the UI drifted."
            ),
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "snapshot_id": types.Schema(type=types.Type.STRING, description="Snapshot ID from uia_snapshot."),
                    "ref": types.Schema(type=types.Type.INTEGER, description="Control ref integer."),
                    "action": types.Schema(type=types.Type.STRING, description="invoke|set_value|toggle|select|focus"),
                    "text": types.Schema(type=types.Type.STRING, description="Text for set_value."),
                    "enter": types.Schema(type=types.Type.BOOLEAN, description="Press Enter after set_value."),
                    "allow_focus_type": types.Schema(
                        type=types.Type.BOOLEAN,
                        description="Allow focus+SendKeys fallback if ValuePattern unsupported.",
                    ),
                },
                required=["snapshot_id", "ref", "action"],
            ),
        ),
        types.FunctionDeclaration(
            name="screen_wait_settle",
            description=(
                "Wait until the screen finishes changing and stays quiet using Optimus-safe DXGI dirty-rect "
                "detection (preferred over fixed sleeps)."
            ),
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "timeout_ms": types.Schema(type=types.Type.INTEGER, description="Max wait ms (default 3000)."),
                    "quiet_ms": types.Schema(type=types.Type.INTEGER, description="Quiet period ms (default 350)."),
                    "min_change": types.Schema(type=types.Type.BOOLEAN, description="Require >=1 change first."),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="delegate_complex_task",
            description=(
                "Delegate a complex multi-step desktop goal to Gear 2 (gemini-3.8-flash Planner State Machine: "
                "PLAN -> ACT -> WAIT_UI_SETTLE -> VERIFY -> RECOVER). Do NOT use for simple single-app opens."
            ),
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "goal": types.Schema(type=types.Type.STRING, description="Full user goal to accomplish."),
                    "context": types.Schema(type=types.Type.STRING, description="Optional context hint."),
                },
                required=["goal"],
            ),
        ),
        # Milestone 3: WinRT OCR (Rung 2.5), Vision Grounder (Rung 3), and DPI-exact Input
        types.FunctionDeclaration(
            name="ocr_scan",
            description="Run local native Windows WinRT OCR on the foreground or target window.",
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={"hwnd": types.Schema(type=types.Type.INTEGER, description="Optional window handle.")},
            ),
        ),
        types.FunctionDeclaration(
            name="ocr_find_text",
            description="Find visible text via WinRT OCR and return physical center (cx, cy) coordinates.",
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "query": types.Schema(type=types.Type.STRING, description="Text to find."),
                    "hwnd": types.Schema(type=types.Type.INTEGER, description="Optional window handle."),
                    "exact": types.Schema(type=types.Type.BOOLEAN, description="Require exact match."),
                },
                required=["query"],
            ),
        ),
        types.FunctionDeclaration(
            name="vision_click",
            description=(
                "Rung 3 fallback: capture screen, ground target description using VisionGrounder "
                "(OpenRouter Qwen3-VL / Gemini fallback), show Electric Cyan reticle, and click."
            ),
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "target": types.Schema(type=types.Type.STRING, description="Visual element description."),
                    "button": types.Schema(type=types.Type.STRING, description="left|right|double"),
                },
                required=["target"],
            ),
        ),
        types.FunctionDeclaration(
            name="input_type_text",
            description="Type Unicode text via SendInput (tagged AGENT_INPUT_TAG, clipboard-safe).",
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "text": types.Schema(type=types.Type.STRING, description="Text to type."),
                    "enter": types.Schema(type=types.Type.BOOLEAN, description="Press Enter after typing."),
                },
                required=["text"],
            ),
        ),
        types.FunctionDeclaration(
            name="input_key_combo",
            description="Send a keyboard shortcut combo via SendInput (e.g., ['ctrl', 't']).",
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "keys": types.Schema(
                        type=types.Type.ARRAY,
                        items=types.Schema(type=types.Type.STRING),
                        description="Key names, e.g. ['ctrl', 'c'].",
                    )
                },
                required=["keys"],
            ),
        ),
        types.FunctionDeclaration(
            name="input_scroll",
            description="Scroll via SendInput mouse wheel (positive=up, negative=down).",
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "delta": types.Schema(type=types.Type.INTEGER, description="Wheel delta (e.g., -360 or 360)."),
                    "x": types.Schema(type=types.Type.INTEGER, description="Optional physical X."),
                    "y": types.Schema(type=types.Type.INTEGER, description="Optional physical Y."),
                },
                required=["delta"],
            ),
        ),
        # Milestone 5: Rung 0 Media/Clipboard + Rung 1 File/Shell Tools
        types.FunctionDeclaration(
            name="system_media",
            description="Control Windows media playback or volume (play_pause, next, prev, stop, mute, volume_up, volume_down).",
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "action": types.Schema(type=types.Type.STRING, description="Media/volume action."),
                    "steps": types.Schema(type=types.Type.INTEGER, description="Steps 1..10 for volume (default 1)."),
                },
                required=["action"],
            ),
        ),
        types.FunctionDeclaration(
            name="clipboard_get",
            description="Read text from the Windows clipboard (Privacy Shield protected).",
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={"max_chars": types.Schema(type=types.Type.INTEGER, description="Max chars (default 4000).")},
            ),
        ),
        types.FunctionDeclaration(
            name="clipboard_set",
            description="Write text to the Windows clipboard (Tier 2 confirmation required).",
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={"text": types.Schema(type=types.Type.STRING, description="Text to copy.")},
                required=["text"],
            ),
        ),
        types.FunctionDeclaration(
            name="fs_list",
            description="List files and folders in a directory (supports ~, Desktop, Downloads, Documents).",
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "path": types.Schema(type=types.Type.STRING, description="Directory path or shortcut."),
                    "max_entries": types.Schema(type=types.Type.INTEGER, description="Max entries (default 100)."),
                },
                required=["path"],
            ),
        ),
        types.FunctionDeclaration(
            name="fs_read_text",
            description="Read a UTF-8 text file safely (rejects binaries and files > 5 MB).",
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "path": types.Schema(type=types.Type.STRING, description="File path."),
                    "max_chars": types.Schema(type=types.Type.INTEGER, description="Max chars (default 6000)."),
                },
                required=["path"],
            ),
        ),
        types.FunctionDeclaration(
            name="fs_find",
            description="Search filenames under a root directory (skips .git, node_modules, .venv, AppData, bin, obj).",
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "query": types.Schema(type=types.Type.STRING, description="Filename substring."),
                    "root": types.Schema(type=types.Type.STRING, description="Search root (default ~)."),
                    "max_results": types.Schema(type=types.Type.INTEGER, description="Max results (default 30)."),
                },
                required=["query"],
            ),
        ),
        types.FunctionDeclaration(
            name="win_settings_open",
            description=(
                "Directly open a Windows 11 Settings page via ms-settings URI "
                "(e.g., 'display', 'wifi', 'bluetooth', 'sound', 'privacy', 'apps', 'update' "
                "or full 'ms-settings:...' URI). ALWAYS prefer this over manually clicking through Settings."
            ),
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "uri": types.Schema(
                        type=types.Type.STRING,
                        description="Settings shortcut name ('display', 'sound', 'wifi', ...) or 'ms-settings:...' URI.",
                    )
                },
                required=["uri"],
            ),
        ),
        types.FunctionDeclaration(
            name="shell_run",
            description="Run a PowerShell command (Tier 2 confirmation required; destructive commands hard-blocked).",
            behavior=types.Behavior.NON_BLOCKING,
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "command": types.Schema(type=types.Type.STRING, description="PowerShell command."),
                    "timeout_s": types.Schema(type=types.Type.INTEGER, description="Timeout seconds (default 15)."),
                    "cwd": types.Schema(type=types.Type.STRING, description="Optional working directory."),
                },
                required=["command"],
            ),
        ),
    ]

    if mcp_bridge is not None:
        for spec in mcp_bridge.tools.values():
            decls.append(
                types.FunctionDeclaration(
                    name=spec.exposed_name,
                    description=spec.description,
                    behavior=types.Behavior.NON_BLOCKING,
                    parameters_json_schema=spec.input_schema,
                )
            )
    return decls


class ToolExecutor:
    """Executes WinSkydive tools with Guardrails enforcement and latency tracking."""

    def __init__(
        self,
        config: Config,
        windriver: WinDriverClient,
        browser: BrowserBridgeServer,
        guardrails: Guardrails,
        confirm_cb: ConfirmCallback | None = None,
        planner: Any | None = None,
        grounder: Any | None = None,
        mcp_bridge: Any | None = None,
        abort_event: asyncio.Event | None = None,
        on_frame: FrameCallback | None = None,
        verify_effects: bool = True,
    ) -> None:
        self.config = config
        self.windriver = windriver
        self.browser = browser
        self.guardrails = guardrails
        self.confirm_cb = confirm_cb
        self.planner = planner
        self.grounder = grounder
        self.mcp_bridge = mcp_bridge
        self.abort_event = abort_event
        self.on_frame = on_frame
        self.verify_effects = verify_effects
        self._last_tab_url: dict[int | str, str] = {}
        self._last_ref_labels: dict[int, str] = {}

    async def _push_frame_from_cap(self, cap: dict[str, Any] | None) -> None:
        if not cap or cap.get("redacted") or self.on_frame is None:
            return
        b64 = cap.get("jpeg_b64")
        if not b64:
            return
        try:
            await self.on_frame(base64.b64decode(b64))
        except Exception:
            pass

    async def _capture_light_state(self, *, include_image: bool = False) -> dict[str, Any]:
        try:
            return await self.windriver.screen_capture_state(max_width=1024, quality=60, include_image=include_image) or {}
        except Exception:
            return {}

    async def _execute_and_verify(self, name: str, params: dict[str, Any]) -> Any:
        before = await self._capture_light_state(include_image=False)
        before_hash = before.get("screen_hash")
        before_hwnd = before.get("hwnd")
        before_title = before.get("title")

        result = await self._dispatch(name, params)

        # Wait briefly for UI/window effect
        await asyncio.sleep(0.24)
        after = await self._capture_light_state(include_image=bool(self.on_frame))
        await self._push_frame_from_cap(after)

        after_hash = after.get("screen_hash")
        after_hwnd = after.get("hwnd")
        after_title = after.get("title")

        # Determine ground-truth effect
        screen_changed = bool(before_hash and after_hash and before_hash != "REDACTED" and after_hash != "REDACTED" and before_hash != after_hash)
        window_changed = bool((after_hwnd and after_hwnd != before_hwnd) or (after_title and after_title != before_title))
        verified = screen_changed or window_changed

        # Automatic UIA no-op click fallback for Electron / WebView2 / WhatsApp Desktop ListItem controls
        if (
            name == "uia_act"
            and str(params.get("action") or "").lower() in ("invoke", "select", "toggle")
            and isinstance(result, dict)
            and result.get("ok")
            and not verified
        ):
            rect = result.get("rect")
            if isinstance(rect, dict) and rect.get("width", 0) > 2 and rect.get("height", 0) > 2:
                cx = int(rect["x"] + rect["width"] / 2)
                cy = int(rect["y"] + rect["height"] / 2)
                expected_hwnd = after_hwnd or before_hwnd or None
                try:
                    click_res = await self.windriver.input_click_phys(
                        cx, cy, button="left", expected_hwnd=expected_hwnd, show_reticle=True
                    )
                    await asyncio.sleep(0.26)
                    after2 = await self._capture_light_state(include_image=bool(self.on_frame))
                    await self._push_frame_from_cap(after2)
                    s2 = bool(before_hash and after2.get("screen_hash") and after2.get("screen_hash") != "REDACTED" and after2.get("screen_hash") != before_hash)
                    w2 = bool((after2.get("hwnd") and after2.get("hwnd") != before_hwnd) or (after2.get("title") and after2.get("title") != before_title))
                    verified = s2 or w2
                    screen_changed = s2
                    window_changed = w2
                    after = after2
                    result["noop_fallback_click"] = {"cx": cx, "cy": cy, "click": click_res, "screen_changed": s2}
                    trace_event("uia", "noop_fallback_click", data={"cx": cx, "cy": cy, "screen_changed": s2, "window_changed": w2})
                except Exception as exc:
                    result["noop_fallback_error"] = str(exc)

        if name == "browser_act" and isinstance(result, dict) and result.get("ok"):
            verified = True

        if isinstance(result, dict):
            result["verified_effect"] = verified
            result["screen_changed"] = screen_changed
            result["window_changed"] = window_changed
            result["before_foreground"] = {"hwnd": before_hwnd, "title": before_title, "process": before.get("process")}
            result["after_foreground"] = {"hwnd": after.get("hwnd"), "title": after.get("title"), "process": after.get("process")}
            if not verified:
                result["status"] = "no_effect"
                result["next_action_hint"] = (
                    "NO VISUAL OR WINDOW CHANGE DETECTED. Do NOT tell the user it is done. "
                    "Re-inspect fresh UIA/screen and retry using the next rung (UIA bbox physical click -> OCR -> vision_click)."
                )
        return result

    async def execute(self, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        params = dict(args or {})
        t0 = time.perf_counter()

        tab_key: int | str = params.get("tab_id", "active")
        current_url = self._last_tab_url.get(tab_key, self._last_tab_url.get("active", ""))
        target_label = ""
        if params.get("ref") is not None:
            try:
                target_label = self._last_ref_labels.get(int(params["ref"]), "")
            except (TypeError, ValueError):
                target_label = ""

        decision = self.guardrails.classify(
            name,
            params,
            current_url=current_url,
            target_label=target_label,
        )

        if decision.tier == ActionTier.TIER_3_BLOCK:
            return {"ok": False, "error": decision.reason, "message": decision.summary}

        if decision.tier == ActionTier.TIER_2_CONFIRM:
            allowed = False
            if self.confirm_cb is not None:
                allowed = await self.confirm_cb(decision.summary)
            if not allowed:
                return {"ok": False, "error": "USER_CANCELLED", "message": f"Denied: {decision.summary}"}

        try:
            if self.verify_effects and name in _MUTATING_UI_TOOLS:
                result = await self._execute_and_verify(name, params)
            else:
                result = await self._dispatch(name, params)
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
            return {"ok": True, "result": result, "elapsed_ms": elapsed_ms}
        except (RpcError, BrowserBridgeError, ConnectionError, TimeoutError, ValueError) as exc:
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
            logger.error("Tool failed tool=%s elapsed_ms=%.1f err=%s", name, elapsed_ms, exc)
            return {"ok": False, "error": str(exc), "elapsed_ms": elapsed_ms}
        except Exception as exc:
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
            logger.exception("Unexpected tool error tool=%s elapsed_ms=%.1f", name, elapsed_ms)
            return {"ok": False, "error": f"UNEXPECTED_ERROR: {exc}", "elapsed_ms": elapsed_ms}

    async def _dispatch(self, name: str, params: dict[str, Any]) -> Any:
        if name == "app_launch_or_focus":
            return await self.windriver.launch_or_focus(str(params["query"]))

        if name == "window_list":
            return await self.windriver.list_windows()

        if name == "window_focus":
            hwnd = int(params["hwnd"]) if params.get("hwnd") is not None else None
            query = str(params["query"]) if params.get("query") else None
            return await self.windriver.focus_window(hwnd=hwnd, query=query)

        if name == "app_close":
            return await self.windriver.app_close(
                str(params["query"]),
                force=bool(params.get("force", False)),
                close_all=bool(params.get("close_all", True)),
            )

        if name == "window_close":
            hwnd = int(params["hwnd"]) if params.get("hwnd") is not None else None
            return await self.windriver.window_close(hwnd=hwnd, force=bool(params.get("force", False)))

        if name == "browser_list_tabs":
            return await self.browser.list_tabs()

        if name == "browser_open_tab":
            res = await self.browser.open_tab(
                url=str(params["url"]),
                active=bool(params.get("active", True)),
                reuse_if_open=bool(params.get("reuse_if_open", False)),
                wait_for_load=bool(params.get("wait_for_load", True)),
            )
            if isinstance(res, dict) and res.get("url"):
                self._last_tab_url["active"] = res["url"]
                if res.get("tab_id") is not None:
                    self._last_tab_url[res["tab_id"]] = res["url"]
            return res

        if name == "browser_focus_tab":
            tab_id = int(params["tab_id"]) if params.get("tab_id") is not None else None
            query = str(params["query"]) if params.get("query") else None
            res = await self.browser.focus_tab(tab_id=tab_id, query=query)
            if isinstance(res, dict) and res.get("url"):
                self._last_tab_url["active"] = res["url"]
                if res.get("tab_id") is not None:
                    self._last_tab_url[res["tab_id"]] = res["url"]
            return res

        if name == "browser_wait_ready":
            return await self.browser.act(
                "wait_ready",
                tab_id=params.get("tab_id", "active"),
                selector=params.get("selector"),
                timeout_ms=int(params.get("timeout_ms", self.config.browser_wait_ready_ms)),
            )

        if name == "browser_dom_snapshot":
            res = await self.browser.dom_snapshot(
                tab_id=params.get("tab_id", "active"),
                max_elements=int(params.get("max_elements", 120)),
            )
            if isinstance(res, dict):
                if res.get("url"):
                    self._last_tab_url["active"] = res["url"]
                    if res.get("tab_id") is not None:
                        self._last_tab_url[res["tab_id"]] = res["url"]
                self._last_ref_labels = {
                    int(el["ref"]): str(el.get("name") or el.get("placeholder") or "")
                    for el in (res.get("elements") or [])
                    if isinstance(el, dict) and "ref" in el
                }
            return res

        if name == "browser_act":
            return await self.browser.act(
                action=str(params["action"]),
                tab_id=params.get("tab_id", "active"),
                ref=int(params["ref"]) if params.get("ref") is not None else None,
                selector=params.get("selector"),
                text=str(params["text"]) if params.get("text") is not None else None,
                enter=bool(params.get("enter", False)),
                timeout_ms=int(params.get("timeout_ms", self.config.browser_wait_ready_ms)),
            )

        if name == "uia_snapshot":
            return await self.windriver.uia_snapshot(
                hwnd=int(params["hwnd"]) if params.get("hwnd") is not None else None,
                max_nodes=int(params.get("max_nodes", 300)),
                timeout_ms=int(params.get("timeout_ms", 350)),
            )

        if name == "uia_act":
            return await self.windriver.uia_act(
                snapshot_id=str(params["snapshot_id"]),
                ref=int(params["ref"]),
                action=str(params["action"]),
                text=str(params["text"]) if params.get("text") is not None else None,
                enter=bool(params.get("enter", False)),
                allow_focus_type=bool(params.get("allow_focus_type", False)),
            )

        if name == "screen_wait_settle":
            return await self.windriver.screen_wait_settle(
                timeout_ms=int(params.get("timeout_ms", 3000)),
                quiet_ms=int(params.get("quiet_ms", 350)),
                min_change=bool(params.get("min_change", True)),
            )

        if name == "delegate_complex_task":
            if self.planner is None:
                raise ValueError("PLANNER_NOT_CONFIGURED")
            outcome = await self.planner.run(
                goal=str(params["goal"]),
                context_hint=str(params.get("context") or ""),
                abort_event=self.abort_event,
            )
            return outcome.model_dump()

        if name == "ocr_scan":
            hwnd = int(params["hwnd"]) if params.get("hwnd") is not None else None
            return await self.windriver.ocr_scan(hwnd=hwnd)

        if name == "ocr_find_text":
            hwnd = int(params["hwnd"]) if params.get("hwnd") is not None else None
            return await self.windriver.ocr_find_text(
                query=str(params["query"]),
                hwnd=hwnd,
                exact=bool(params.get("exact", False)),
            )

        if name == "vision_click":
            if self.grounder is None:
                raise ValueError("GROUNDER_NOT_CONFIGURED")
            cap = await self.windriver.screen_capture_state(include_image=True)
            if cap.get("redacted"):
                return {"ok": False, "error": "BLOCKED_PRIVACY_WINDOW", "redacted": True}
            grounded = await self.grounder.locate_element(
                str(params["target"]),
                cap.get("jpeg_b64"),
                cap.get("capture_rect") or {},
                redacted=bool(cap.get("redacted")),
            )
            if not grounded.found:
                return {"ok": False, "error": grounded.reason or "ELEMENT_NOT_FOUND", "grounding": grounded.model_dump()}
            click_res = await self.windriver.input_click_phys(
                grounded.phys_x,
                grounded.phys_y,
                button=str(params.get("button") or "left"),
                expected_hwnd=cap.get("hwnd") or None,
                show_reticle=True,
            )
            return {"ok": bool(click_res.get("ok")), "grounding": grounded.model_dump(), "click": click_res}

        if name == "input_type_text":
            return await self.windriver.input_type_text(
                str(params["text"]),
                enter=bool(params.get("enter", False)),
            )

        if name == "input_key_combo":
            return await self.windriver.input_key_combo([str(k) for k in (params.get("keys") or [])])

        if name == "input_scroll":
            return await self.windriver.input_scroll(
                int(params["delta"]),
                x=int(params["x"]) if params.get("x") is not None else None,
                y=int(params["y"]) if params.get("y") is not None else None,
            )

        if name == "system_media":
            return await self.windriver.system_media(
                str(params["action"]),
                steps=int(params.get("steps", 1)),
            )

        if name == "clipboard_get":
            return await self.windriver.clipboard_get(max_chars=int(params.get("max_chars", 4000)))

        if name == "clipboard_set":
            return await self.windriver.clipboard_set(str(params.get("text", "")))

        if name == "fs_list":
            return await sys_tools.fs_list(str(params["path"]), max_entries=int(params.get("max_entries", 100)))

        if name == "fs_read_text":
            return await sys_tools.fs_read_text(str(params["path"]), max_chars=int(params.get("max_chars", 6000)))

        if name == "fs_find":
            return await sys_tools.fs_find(
                str(params["query"]),
                root=str(params.get("root", "~")),
                max_results=int(params.get("max_results", 30)),
            )

        if name == "shell_run":
            return await sys_tools.shell_run(
                str(params["command"]),
                timeout_s=int(params.get("timeout_s", 15)),
                cwd=str(params["cwd"]) if params.get("cwd") else None,
            )

        if name == "shell_start":
            if not hasattr(self, "_pshell"):
                self._pshell = PersistentShell()
            return await self._pshell.start(str(params["command"]), timeout_s=float(params.get("timeout_s", 3.0)))

        if name == "shell_poll":
            if not hasattr(self, "_pshell"):
                self._pshell = PersistentShell()
            return self._pshell.poll(str(params["op_id"]))

        if name == "shell_cancel":
            if not hasattr(self, "_pshell"):
                self._pshell = PersistentShell()
            return self._pshell.cancel(str(params["op_id"]))

        if name == "office_read_write":
            return office_read_write(
                str(params["path"]),
                action=str(params.get("action", "read")),
                rows=params.get("rows"),
                max_rows=int(params.get("max_rows", 200)),
            )

        if name == "win_settings_open":
            return win_settings_open(str(params["uri"]))

        if name == "fs_batch_summary":
            return fs_batch_summary(str(params["root"]), pattern=str(params.get("pattern", "*")))

        if name == "browser_bg_fetch":
            return browser_bg_fetch(str(params["url"]), max_chars=int(params.get("max_chars", 8000)))

        if name == "overlay_annotate":
            return await self.windriver.overlay_annotate(list(params.get("annotations") or []))

        if name == "uia_invoke_ref":
            return await self.windriver.uia_invoke_ref(
                int(params["ref_id"]),
                str(params.get("state_id") or ""),
                action=str(params.get("action") or "invoke"),
                value=str(params["value"]) if params.get("value") is not None else None,
                enter=bool(params.get("enter", False)),
                expected_state_id=str(params["expected_state_id"]) if params.get("expected_state_id") else None,
            )

        if name.startswith("mcp_") and self.mcp_bridge is not None:
            return await self.mcp_bridge.call(name, params)

        raise ValueError(f"UNKNOWN_TOOL: {name}")

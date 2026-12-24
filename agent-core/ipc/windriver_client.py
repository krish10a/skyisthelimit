from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Any, Callable

import websockets
from websockets.asyncio.client import ClientConnection
from websockets.exceptions import WebSocketException

from telemetry import current_trace_id

logger = logging.getLogger(__name__)


class RpcError(RuntimeError):
    """Raised when a remote JSON-RPC call fails."""


class WinDriverClient:
    """Async WebSocket JSON-RPC client connecting to WinDriver (ws://127.0.0.1:18789)."""

    def __init__(
        self,
        url: str = "ws://127.0.0.1:18789",
        timeout_s: float = 15.0,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.url = url
        self.timeout_s = timeout_s
        self.on_event = on_event
        self._ws: ClientConnection | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._closing = False
        self.last_ready_data: dict[str, Any] = {}

    @property
    def is_connected(self) -> bool:
        return self._ws is not None and self._ws.state.name == "OPEN"

    async def connect(self, timeout_s: float = 5.0) -> None:
        self._closing = False
        self._loop = asyncio.get_running_loop()
        self._ws = await asyncio.wait_for(
            websockets.connect(self.url, max_size=8 * 1024 * 1024),
            timeout=timeout_s,
        )
        self._reader_task = asyncio.create_task(self._read_loop(), name="windriver-reader")

    async def ensure_connected(self) -> None:
        if self.is_connected:
            return
        await self.connect()

    async def _read_loop(self) -> None:
        assert self._ws is not None
        try:
            async for raw in self._ws:
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    logger.warning("WinDriver sent non-JSON frame: %r", raw[:120])
                    continue

                if "event" in msg:
                    ev = str(msg["event"])
                    data = msg.get("data") or {}
                    if ev == "driver.ready" and isinstance(data, dict):
                        self.last_ready_data = data
                    if self.on_event:
                        self.on_event(ev, data)
                    continue

                req_id = msg.get("id")
                if req_id and req_id in self._pending:
                    fut = self._pending.pop(req_id)
                    if not fut.done():
                        fut.set_result(msg)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("WinDriver reader disconnected: %s", exc)
        finally:
            self._fail_pending(ConnectionError("WinDriver connection closed"))

    def _fail_pending(self, exc: Exception) -> None:
        for req_id, fut in list(self._pending.items()):
            self._pending.pop(req_id, None)
            if not fut.done():
                fut.set_exception(exc)

    async def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout_s: float | None = None,
    ) -> Any:
        await self.ensure_connected()
        assert self._ws is not None

        req_id = f"wd_{uuid.uuid4().hex[:10]}"
        trace_id = current_trace_id.get()
        payload = {"id": req_id, "method": method, "params": params or {}, "trace_id": trace_id}
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut

        t0 = time.perf_counter()
        try:
            await self._ws.send(json.dumps(payload))
            resp = await asyncio.wait_for(fut, timeout=timeout_s or self.timeout_s)
        except Exception as exc:
            self._pending.pop(req_id, None)
            elapsed_ms = (time.perf_counter() - t0) * 1000
            logger.error("WinDriver call failed method=%s elapsed_ms=%.1f err=%s", method, elapsed_ms, exc)
            raise

        if not resp.get("ok"):
            err = str(resp.get("error") or "UNKNOWN_RPC_ERROR")
            elapsed_ms = (time.perf_counter() - t0) * 1000
            logger.error("WinDriver RPC error method=%s elapsed_ms=%.1f err=%s", method, elapsed_ms, err)
            raise RpcError(f"{method}: {err}")

        return resp.get("result")

    @staticmethod
    def _swallow_notify_exc(task: asyncio.Task[Any]) -> None:
        if task.cancelled():
            return
        try:
            exc = task.exception()
        except Exception:
            return
        if exc is not None and not isinstance(exc, (ConnectionError, WebSocketException)):
            # Non-blocking fire-and-forget notifications never spam logs on transport errors.
            return

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        """Cross-thread-safe, non-blocking fire-and-forget JSON-RPC notification (zero logging)."""
        if self._closing or not self.is_connected:
            return
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        payload = json.dumps({"method": method, "params": params or {}})

        def _schedule() -> None:
            if self._closing or not self.is_connected or self._ws is None:
                return
            try:
                task = asyncio.create_task(self._ws.send(payload))
                task.add_done_callback(self._swallow_notify_exc)
            except RuntimeError:
                pass

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None

        if running is loop:
            _schedule()
        else:
            try:
                loop.call_soon_threadsafe(_schedule)
            except RuntimeError:
                pass

    def ui_audio_level(self, frame: dict[str, Any]) -> None:
        """Send high-frequency ui.audio_level frame without logging or awaiting."""
        self.notify("ui.audio_level", frame)

    async def close(self) -> None:
        self._closing = True
        if self._reader_task:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except asyncio.CancelledError:
                pass
            self._reader_task = None
        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        self._fail_pending(ConnectionError("WinDriver client closed"))

    # Convenience typed methods
    async def ping(self) -> dict[str, Any]:
        return await self.call("system.ping")

    async def list_apps(self) -> dict[str, Any]:
        return await self.call("app.list")

    async def reindex_apps(self) -> dict[str, Any]:
        return await self.call("app.reindex")

    async def launch_or_focus(self, query: str) -> dict[str, Any]:
        return await self.call("app.launch_or_focus", {"query": query})

    async def app_close(self, query: str, *, force: bool = False, close_all: bool = True) -> dict[str, Any]:
        return await self.call("app.close", {"query": query, "force": force, "close_all": close_all})

    async def window_close(self, hwnd: int | None = None, *, force: bool = False) -> dict[str, Any]:
        params: dict[str, Any] = {"force": force}
        if hwnd is not None:
            params["hwnd"] = hwnd
        return await self.call("window.close", params)

    async def list_windows(self) -> list[dict[str, Any]]:
        return await self.call("window.list")

    async def get_foreground(self) -> dict[str, Any] | None:
        return await self.call("window.get_foreground")

    async def focus_window(self, hwnd: int | None = None, query: str | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if hwnd is not None:
            params["hwnd"] = hwnd
        if query is not None:
            params["query"] = query
        return await self.call("window.focus", params)

    # Milestone 2: Native UIA3 Worker
    async def uia_snapshot(
        self,
        hwnd: int | None = None,
        max_nodes: int = 300,
        max_controls: int = 96,
        timeout_ms: int = 350,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "max_nodes": max_nodes,
            "max_controls": max_controls,
            "timeout_ms": timeout_ms,
        }
        if hwnd is not None:
            params["hwnd"] = hwnd
        return await self.call("uia.snapshot", params)

    async def uia_act(
        self,
        snapshot_id: str,
        ref: int,
        action: str,
        *,
        text: str | None = None,
        enter: bool = False,
        allow_focus_type: bool = False,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "snapshot_id": snapshot_id,
            "ref": ref,
            "action": action,
            "enter": enter,
            "allow_focus_type": allow_focus_type,
        }
        if text is not None:
            params["text"] = text
        return await self.call("uia.act", params)

    # Milestone 2: Optimus-safe DXGI Screen Settle & Capture State
    async def screen_wait_settle(
        self,
        timeout_ms: int = 3000,
        quiet_ms: int = 350,
        min_change: bool = True,
    ) -> dict[str, Any]:
        return await self.call(
            "screen.wait_settle",
            {"timeout_ms": timeout_ms, "quiet_ms": quiet_ms, "min_change": min_change},
            timeout_s=max(self.timeout_s, timeout_ms / 1000.0 + 3.0),
        )

    async def screen_capture_state(
        self,
        max_width: int = 1280,
        quality: int = 70,
        include_image: bool = False,
    ) -> dict[str, Any]:
        return await self.call(
            "screen.capture_state",
            {"max_width": max_width, "quality": quality, "include_image": include_image},
        )

    # Milestone 2: WPF Floating Pill & Review Sheet
    async def ui_set_state(
        self,
        state: str,
        status_text: str | None = None,
        gear: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"state": state}
        if status_text is not None:
            params["status_text"] = status_text
        if gear is not None:
            params["gear"] = gear
        return await self.call("ui.set_state", params)

    async def ui_show_review(
        self,
        review_id: str,
        summary: str,
        detail: str | None = None,
        tier: int = 2,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"review_id": review_id, "summary": summary, "tier": tier}
        if detail is not None:
            params["detail"] = detail
        return await self.call("ui.show_review", params)

    async def ui_hide_review(self, review_id: str | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if review_id is not None:
            params["review_id"] = review_id
        return await self.call("ui.hide_review", params)

    # Milestone 3: WinRT OCR (Rung 2.5)
    async def ocr_scan(self, hwnd: int | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if hwnd is not None:
            params["hwnd"] = hwnd
        return await self.call("ocr.scan", params)

    async def ocr_find_text(self, query: str, hwnd: int | None = None, exact: bool = False) -> dict[str, Any]:
        params: dict[str, Any] = {"query": query, "exact": exact}
        if hwnd is not None:
            params["hwnd"] = hwnd
        return await self.call("ocr.find_text", params)

    # Milestone 3: DPI-Exact SendInput & Hardware Interrupt Hooks
    async def input_set_watch_mode(self, enabled: bool) -> dict[str, Any]:
        return await self.call("input.set_watch_mode", {"enabled": enabled})

    async def input_click_phys(
        self,
        x: int,
        y: int,
        *,
        button: str = "left",
        expected_hwnd: int | None = None,
        show_reticle: bool = True,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"x": x, "y": y, "button": button, "show_reticle": show_reticle}
        if expected_hwnd is not None:
            params["expected_hwnd"] = expected_hwnd
        return await self.call("input.click_phys", params)

    async def input_click_norm(
        self,
        x: float,
        y: float,
        *,
        capture_rect: dict[str, int] | None = None,
        button: str = "left",
        expected_hwnd: int | None = None,
        show_reticle: bool = True,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"x": x, "y": y, "button": button, "show_reticle": show_reticle}
        if capture_rect is not None:
            params["capture_rect"] = capture_rect
        if expected_hwnd is not None:
            params["expected_hwnd"] = expected_hwnd
        return await self.call("input.click_norm", params)

    async def input_type_text(
        self,
        text: str,
        *,
        enter: bool = False,
        expected_hwnd: int | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"text": text, "enter": enter}
        if expected_hwnd is not None:
            params["expected_hwnd"] = expected_hwnd
        return await self.call("input.type_text", params)

    async def input_key_combo(self, keys: list[str]) -> dict[str, Any]:
        return await self.call("input.key_combo", {"keys": keys})

    async def input_scroll(self, delta: int, x: int | None = None, y: int | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"delta": delta}
        if x is not None:
            params["x"] = x
        if y is not None:
            params["y"] = y
        return await self.call("input.scroll", params)

    # Milestone 3: Multi-Monitor Click-Through Overlay
    async def overlay_show_target(self, x: int, y: int, label: str | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"x": x, "y": y}
        if label is not None:
            params["label"] = label
        return await self.call("overlay.show_target", params)

    async def overlay_show_badges(self, badges: list[dict[str, Any]]) -> dict[str, Any]:
        return await self.call("overlay.show_badges", {"badges": badges})

    async def overlay_clear(self) -> dict[str, Any]:
        return await self.call("overlay.clear")

    # Milestone 4: Change-Gated Screen Streamer + Voice Waveform + Settings
    async def screen_start_stream(
        self,
        *,
        max_fps: float = 1.0,
        max_width: int = 1024,
        quality: int = 65,
    ) -> dict[str, Any]:
        return await self.call(
            "screen.start_stream",
            {"max_fps": max_fps, "max_width": max_width, "quality": quality},
        )

    async def screen_stop_stream(self) -> dict[str, Any]:
        return await self.call("screen.stop_stream")

    async def ui_set_voice_level(
        self,
        rms: float,
        partial_text: str | None = None,
        mode: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"rms": max(0.0, min(1.0, float(rms)))}
        if partial_text is not None:
            params["partial_text"] = partial_text
        if mode is not None:
            params["mode"] = mode
        return await self.call("ui.set_voice_level", params)

    async def ui_update_status(
        self,
        *,
        browser_connected: bool = False,
        voice_ready: bool = False,
        voice_mode: str = "local",
        live_active: bool = False,
        show_reticles: bool = True,
        echo_gate: bool = True,
    ) -> dict[str, Any]:
        return await self.call(
            "ui.update_status",
            {
                "browser_connected": browser_connected,
                "voice_ready": voice_ready,
                "voice_mode": voice_mode,
                "live_active": live_active,
                "show_reticles": show_reticles,
                "echo_gate": echo_gate,
            },
        )

    # Milestone 5: Native Media, Volume & Clipboard (Rung 0)
    async def system_media(self, action: str, steps: int = 1) -> dict[str, Any]:
        return await self.call("system.media", {"action": action, "steps": steps})

    async def clipboard_get(self, max_chars: int = 4000) -> dict[str, Any]:
        return await self.call("system.clipboard_get", {"max_chars": max_chars})

    async def clipboard_set(self, text: str) -> dict[str, Any]:
        return await self.call("system.clipboard_set", {"text": text})

    # v3.0.1: State ID, Frame-Settle, Summon Context, Overlay Coaching, Grace Window, UIA invoke_ref
    async def state_get(self) -> dict[str, Any]:
        return await self.call("state.get")

    async def capture_wait_settled(
        self,
        *,
        sample_ms: int = 80,
        stable_frames: int = 2,
        timeout_ms: int = 1800,
    ) -> dict[str, Any]:
        return await self.call(
            "capture.wait_settled",
            {"sample_ms": sample_ms, "stable_frames": stable_frames, "timeout_ms": timeout_ms},
        )

    async def context_summon_snapshot(self) -> dict[str, Any]:
        return await self.call("context.summon_snapshot")

    async def uia_invoke_ref(
        self,
        ref_id: int,
        state_id: str,
        action: str = "invoke",
        *,
        value: str | None = None,
        enter: bool = False,
        expected_state_id: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"ref_id": ref_id, "state_id": state_id, "action": action, "enter": enter}
        if value is not None:
            params["value"] = value
        if expected_state_id is not None:
            params["expected_state_id"] = expected_state_id
        return await self.call("uia.invoke_ref", params)

    async def overlay_annotate(self, annotations: list[dict[str, Any]]) -> dict[str, Any]:
        return await self.call("overlay.annotate", {"annotations": annotations})

    async def overlay_edge_glow(self, active: bool) -> dict[str, Any]:
        return await self.call("overlay.edge_glow", {"active": active})

    async def overlay_show_review_pointer(self, x: int, y: int, label: str | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"x": x, "y": y}
        if label is not None:
            params["label"] = label
        return await self.call("overlay.show_review_pointer", params)

    async def input_set_grace_window(self, duration_ms: int = 1000) -> dict[str, Any]:
        return await self.call("input.set_grace_window", {"duration_ms": duration_ms})

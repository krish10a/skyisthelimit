from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Any, Callable

import websockets
from websockets.asyncio.server import Server, ServerConnection

from telemetry import current_trace_id, trace_event

logger = logging.getLogger(__name__)


class BrowserBridgeError(RuntimeError):
    """Raised when the browser extension bridge fails or is disconnected."""


class BrowserBridgeServer:
    """Async WebSocket JSON-RPC server accepting the Chrome/Edge MV3 extension on 127.0.0.1:18790."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 18790,
        timeout_s: float = 15.0,
        on_status: Callable[[bool, dict[str, Any]], None] | None = None,
    ) -> None:
        if host not in ("127.0.0.1", "localhost"):
            raise ValueError(f"BrowserBridgeServer must bind strictly to localhost, got {host!r}")
        self.host = host
        self.port = port
        self.timeout_s = timeout_s
        self.on_status = on_status

        self._server: Server | None = None
        self._client: ServerConnection | None = None
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self.extension_info: dict[str, Any] = {}

    @property
    def is_connected(self) -> bool:
        return self._client is not None and self._client.state.name == "OPEN"

    async def start(self) -> None:
        self._server = await websockets.serve(
            self._handle_client,
            self.host,
            self.port,
            max_size=8 * 1024 * 1024,
        )
        # Capture actual port if port=0 was passed (useful in unit tests).
        sockets = self._server.sockets
        if sockets:
            self.port = sockets[0].getsockname()[1]
        logger.info("BrowserBridgeServer listening strictly on ws://%s:%d", self.host, self.port)

    async def stop(self) -> None:
        if self._client:
            try:
                await self._client.close()
            except Exception:
                pass
            self._client = None
        if self._server:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        self._fail_pending(ConnectionError("BrowserBridgeServer stopped"))

    async def _handle_client(self, ws: ServerConnection) -> None:
        self._client = ws
        logger.info("Browser extension connected")
        if self.on_status:
            self.on_status(True, self.extension_info)

        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                if msg.get("type") == "ping":
                    await ws.send(json.dumps({"type": "pong", "ts": time.time()}))
                    continue

                if "event" in msg:
                    ev = str(msg["event"])
                    data = msg.get("data") or {}
                    if ev == "browser.ready" and isinstance(data, dict):
                        self.extension_info = data
                        if self.on_status:
                            self.on_status(True, data)
                    continue

                req_id = msg.get("id")
                if req_id and req_id in self._pending:
                    fut = self._pending.pop(req_id)
                    if not fut.done():
                        fut.set_result(msg)
        except Exception as exc:
            logger.warning("Browser extension disconnected: %s", exc)
        finally:
            if self._client is ws:
                self._client = None
                self.extension_info = {}
                self._fail_pending(ConnectionError("Browser extension disconnected"))
                if self.on_status:
                    self.on_status(False, {})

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
        if not self.is_connected or self._client is None:
            raise BrowserBridgeError("BROWSER_EXT_DISCONNECTED: Load browser-ext/ in Chrome/Edge first.")

        req_id = f"br_{uuid.uuid4().hex[:10]}"
        trace_id = current_trace_id.get()
        payload = {"id": req_id, "method": method, "params": params or {}, "trace_id": trace_id}
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut

        t0 = time.perf_counter()
        try:
            await self._client.send(json.dumps(payload))
            resp = await asyncio.wait_for(fut, timeout=timeout_s or self.timeout_s)
        except Exception as exc:
            self._pending.pop(req_id, None)
            elapsed_ms = (time.perf_counter() - t0) * 1000
            logger.error("Browser RPC failed method=%s elapsed_ms=%.1f err=%s", method, elapsed_ms, exc)
            trace_event("browser_ext", f"{method}.fail", level="ERROR", trace_id=trace_id, elapsed_ms=elapsed_ms, data={"error": str(exc)[:200]})
            raise

        resp_trace = str(resp.get("trace_id") or trace_id)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        if not resp.get("ok"):
            err = str(resp.get("error") or "UNKNOWN_BROWSER_ERROR")
            logger.error("Browser RPC error method=%s elapsed_ms=%.1f err=%s", method, elapsed_ms, err)
            trace_event("browser_ext", f"{method}.err", level="ERROR", trace_id=resp_trace, elapsed_ms=elapsed_ms, data={"error": err, "meta": resp.get("meta")})
            raise BrowserBridgeError(f"{method}: {err}")

        trace_event("browser_ext", f"{method}.ok", trace_id=resp_trace, elapsed_ms=elapsed_ms, data=resp.get("meta") or {})
        return resp.get("result")

    # Convenience typed methods
    async def ping(self) -> dict[str, Any]:
        return await self.call("browser.ping")

    async def list_tabs(self) -> list[dict[str, Any]]:
        return await self.call("browser.list_tabs")

    async def open_tab(
        self,
        url: str,
        active: bool = True,
        reuse_if_open: bool = False,
        wait_for_load: bool = True,
    ) -> dict[str, Any]:
        return await self.call(
            "browser.open_tab",
            {
                "url": url,
                "active": active,
                "reuse_if_open": reuse_if_open,
                "wait_for_load": wait_for_load,
            },
            timeout_s=max(self.timeout_s, 18.0),
        )

    async def focus_tab(self, tab_id: int | None = None, query: str | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if tab_id is not None:
            params["tab_id"] = tab_id
        if query is not None:
            params["query"] = query
        return await self.call("browser.focus_tab", params)

    async def dom_snapshot(self, tab_id: int | str = "active", max_elements: int = 120) -> dict[str, Any]:
        return await self.call("browser.dom_snapshot", {"tab_id": tab_id, "max_elements": max_elements})

    async def act(
        self,
        action: str,
        *,
        tab_id: int | str = "active",
        ref: int | None = None,
        selector: str | None = None,
        text: str | None = None,
        enter: bool = False,
        timeout_ms: int = 8000,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"tab_id": tab_id, "action": action}
        if ref is not None:
            params["ref"] = ref
        if selector is not None:
            params["selector"] = selector
        if text is not None:
            params["text"] = text
        if enter:
            params["enter"] = True
        if action == "wait_ready":
            params["timeout_ms"] = timeout_ms
        return await self.call("browser.act", params, timeout_s=max(self.timeout_s, timeout_ms / 1000 + 4.0))

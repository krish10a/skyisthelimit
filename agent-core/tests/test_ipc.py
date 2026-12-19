import asyncio
import json

import websockets

from ipc.browser_server import BrowserBridgeServer
from ipc.windriver_client import WinDriverClient


async def test_windriver_client_roundtrip() -> None:
    async def mock_driver(ws):
        await ws.send(json.dumps({"event": "driver.ready", "data": {"indexed_apps": 42}}))
        async for raw in ws:
            req = json.loads(raw)
            if req["method"] == "system.ping":
                await ws.send(
                    json.dumps(
                        {
                            "id": req["id"],
                            "ok": True,
                            "result": {"status": "ok", "indexed_apps": 42, "dpi_mode": "PerMonitorV2"},
                            "error": None,
                        }
                    )
                )
            elif req["method"] == "app.launch_or_focus":
                await ws.send(
                    json.dumps(
                        {
                            "id": req["id"],
                            "ok": True,
                            "result": {
                                "status": "focused",
                                "hwnd": 1001,
                                "title": "WhatsApp",
                                "process": "WhatsApp",
                                "elapsed_ms": 18,
                            },
                            "error": None,
                        }
                    )
                )

    server = await websockets.serve(mock_driver, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    client = WinDriverClient(url=f"ws://127.0.0.1:{port}", timeout_s=5.0)
    try:
        await client.connect()
        ping = await client.ping()
        assert ping["indexed_apps"] == 42
        res = await client.launch_or_focus("WhatsApp")
        assert res["status"] == "focused"
        assert res["title"] == "WhatsApp"
    finally:
        await client.close()
        server.close()
        await server.wait_closed()


async def test_browser_bridge_server_roundtrip() -> None:
    bridge = BrowserBridgeServer(host="127.0.0.1", port=0, timeout_s=5.0)
    await bridge.start()

    async def mock_extension() -> None:
        async with websockets.connect(f"ws://127.0.0.1:{bridge.port}") as ws:
            await ws.send(json.dumps({"event": "browser.ready", "data": {"version": "0.1.0"}}))
            # Verify keepalive ping/pong
            await ws.send(json.dumps({"type": "ping", "ts": 1}))
            pong = json.loads(await ws.recv())
            assert pong["type"] == "pong"

            req = json.loads(await ws.recv())
            assert req["method"] == "browser.open_tab"
            await ws.send(
                json.dumps(
                    {
                        "id": req["id"],
                        "ok": True,
                        "result": {"tab_id": 7, "url": req["params"]["url"], "loaded": True},
                        "error": None,
                    }
                )
            )

    ext_task = asyncio.create_task(mock_extension())
    try:
        for _ in range(50):
            if bridge.is_connected:
                break
            await asyncio.sleep(0.02)
        assert bridge.is_connected

        res = await bridge.open_tab("https://gemini.google.com/app")
        assert res["tab_id"] == 7
        assert res["loaded"] is True
        await ext_task
    finally:
        if not ext_task.done():
            ext_task.cancel()
        await bridge.stop()

import asyncio
import json

import websockets

from ipc.windriver_client import WinDriverClient


async def test_m2_uia_dxgi_and_ui_events_roundtrip() -> None:
    received_events: list[tuple[str, dict]] = []
    event_done = asyncio.Event()

    async def mock_driver(ws):
        await ws.send(json.dumps({"event": "driver.ready", "data": {"indexed_apps": 10}}))
        async for raw in ws:
            req = json.loads(raw)
            m = req["method"]
            if m == "uia.snapshot":
                result = {"snapshot_id": "uia_1", "hwnd": 55, "controls": [{"ref": 1, "type": "Edit", "name": "Editor"}]}
            elif m == "uia.act":
                result = {"ok": True, "status": "value_set", "method_used": "ValuePattern", "elapsed_ms": 4}
            elif m == "screen.wait_settle":
                result = {"changed": True, "frames_seen": 3, "elapsed_ms": 180, "backend": "dxgi"}
            elif m == "ui.set_state":
                result = {"state": req["params"]["state"], "ui_attached": True}
            elif m == "ui.show_review":
                result = {"shown": True, "review_id": req["params"]["review_id"]}
                await ws.send(json.dumps({"id": req["id"], "ok": True, "result": result, "error": None}))
                # Simulate push events from PillWindow.
                await ws.send(json.dumps({"event": "ui.command", "data": {"text": "open WhatsApp"}}))
                await ws.send(json.dumps({"event": "ui.review_decision", "data": {"review_id": req["params"]["review_id"], "approved": True}}))
                continue
            else:
                result = {}
            await ws.send(json.dumps({"id": req["id"], "ok": True, "result": result, "error": None}))

    server = await websockets.serve(mock_driver, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    def on_ev(name: str, data: dict) -> None:
        if name in ("ui.command", "ui.review_decision"):
            received_events.append((name, data))
            if len(received_events) >= 2:
                event_done.set()

    client = WinDriverClient(url=f"ws://127.0.0.1:{port}", timeout_s=5.0, on_event=on_ev)
    try:
        await client.connect()
        snap = await client.uia_snapshot(hwnd=55)
        assert snap["snapshot_id"] == "uia_1"

        act = await client.uia_act("uia_1", 1, "set_value", text="hello")
        assert act["ok"] is True

        settle = await client.screen_wait_settle(timeout_ms=1000, quiet_ms=200)
        assert settle["backend"] == "dxgi"

        ui = await client.ui_set_state("busy", "Working", "Gear 2")
        assert ui["state"] == "busy"

        rev = await client.ui_show_review("rev_1", "Allow send?", "WhatsApp Web")
        assert rev["shown"] is True

        await asyncio.wait_for(event_done.wait(), timeout=2.0)
        assert received_events[0] == ("ui.command", {"text": "open WhatsApp"})
        assert received_events[1] == ("ui.review_decision", {"review_id": "rev_1", "approved": True})
    finally:
        await client.close()
        server.close()
        await server.wait_closed()

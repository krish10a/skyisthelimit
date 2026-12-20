from __future__ import annotations

import asyncio
import json
import sys
import wave
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from brain.live_session import (
    LiveSessionManager,
    choose_tool_scheduling,
    is_clean_close_1000,
    is_inactivity_1008,
    is_quota_error,
)
from brain.tools import ToolExecutor
from config import Config
from safety.guardrails import Guardrails
from telemetry import TraceLogger, current_trace_id, trace_scope
from voice.wake_ack import WakeAckPlayer
from voice.wake_word import match_wake_phrase


def test_quota_1011_circuit_breaker_stops_immediately():
    cfg = Config()
    quota_cb = MagicMock()
    mgr = LiveSessionManager(cfg, MagicMock(), on_quota_exhausted=quota_cb)

    assert is_quota_error(RuntimeError("1011 None. You exceeded your current quota")) is True
    assert is_quota_error(RuntimeError("429 RESOURCE_EXHAUSTED")) is True
    assert is_quota_error(ConnectionError("socket reset")) is False

    assert is_clean_close_1000(RuntimeError("1000 None. ")) is True
    assert is_inactivity_1008(RuntimeError("1008 None. Session closed due to client inactivity.")) is True

    # Simulate _duplex_supervisor hitting 1011 once -> must set quota_paused and exit without looping
    async def _run():
        mgr.ensure_connected = AsyncMock(side_effect=RuntimeError("1011 None. You exceeded your current quota"))
        q: asyncio.Queue[bytes] = asyncio.Queue()
        await mgr._duplex_supervisor(q)
        assert mgr.quota_paused is True
        assert mgr.ensure_connected.call_count == 1
        quota_cb.assert_called_once()

    asyncio.run(_run())


def test_wake_phrase_matching_and_inline_command():
    m1 = match_wake_phrase("Hey Sky")
    assert m1 is not None and m1.remainder == ""

    m2 = match_wake_phrase("Hey Sky, open WhatsApp")
    assert m2 is not None and m2.remainder.lower() == "open whatsapp"

    m3 = match_wake_phrase("hey skype close notepad")
    assert m3 is not None and "close notepad" in m3.remainder.lower()

    m4 = match_wake_phrase("haze guy")
    assert m4 is not None

    # Ambient non-wake speech MUST be ignored
    assert match_wake_phrase("so what are we having for dinner tonight") is None
    assert match_wake_phrase("") is None


def test_wake_ack_player_loads_cached_pcm(tmp_path: Path):
    wav_path = tmp_path / "yes_sir.wav"
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(24000)
        wf.writeframes(b"\x00\x00" * 2400)

    player = WakeAckPlayer(wav_path=wav_path)
    assert player.ensure_loaded(auto_generate=False) is True
    pcm = player.get_pcm_bytes()
    assert len(pcm) == 4800


def test_smart_tool_scheduling():
    assert choose_tool_scheduling("uia_snapshot", {"ok": True, "result": {}}) == "SILENT"
    assert choose_tool_scheduling("browser_dom_snapshot", {"ok": True, "result": {}}) == "SILENT"
    assert choose_tool_scheduling("uia_act", {"ok": True, "result": {"verified_effect": False}}) == "INTERRUPT"
    assert choose_tool_scheduling("app_launch_or_focus", {"ok": False, "error": "ERR"}) == "INTERRUPT"
    assert choose_tool_scheduling("uia_act", {"ok": True, "result": {"verified_effect": True}}) == "WHEN_IDLE"


def test_execute_and_verify_uia_noop_triggers_phys_click_fallback():
    cfg = Config()
    wd = MagicMock()
    wd.screen_capture_state = AsyncMock(side_effect=[
        {"screen_hash": "aaa", "hwnd": 100, "title": "WhatsApp", "process": "WhatsApp.Root"},
        {"screen_hash": "aaa", "hwnd": 100, "title": "WhatsApp", "process": "WhatsApp.Root"},
        {"screen_hash": "bbb", "hwnd": 100, "title": "WhatsApp", "process": "WhatsApp.Root"},
    ])
    wd.uia_act = AsyncMock(return_value={"ok": True, "rect": {"x": 100, "y": 200, "width": 80, "height": 40}})
    wd.input_click_phys = AsyncMock(return_value={"ok": True, "phys_x": 140, "phys_y": 220})

    ex = ToolExecutor(cfg, wd, MagicMock(), Guardrails(cfg), verify_effects=True)

    async def _run():
        res = await ex.execute("uia_act", {"snapshot_id": "s1", "ref": 1, "action": "invoke"})
        assert res["ok"] is True
        inner = res["result"]
        assert inner["verified_effect"] is True
        assert "noop_fallback_click" in inner
        wd.input_click_phys.assert_awaited_once()

    asyncio.run(_run())


def test_trace_scope_propagates_contextvar(tmp_path: Path):
    assert current_trace_id.get() == "sys"
    with trace_scope("tr_deadbeef") as tid:
        assert tid == "tr_deadbeef"
        assert current_trace_id.get() == "tr_deadbeef"
    assert current_trace_id.get() == "sys"

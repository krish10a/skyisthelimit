from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

_AGENT_CORE = Path(__file__).resolve().parents[1]
if str(_AGENT_CORE) not in sys.path:
    sys.path.insert(0, str(_AGENT_CORE))

from brain.live_session import LiveSessionManager
from brain.router import LocalRouter
from config import Config
from safety.guardrails import ActionTier, Guardrails
from telemetry import TraceLogger, _sanitize


def test_router_close_routes():
    cfg = Config()
    router = LocalRouter(cfg)

    r1 = router.route("close WhatsApp")
    assert r1 is not None and r1.tool == "app_close" and r1.args == {"query": "WhatsApp", "force": False}

    r2 = router.route("quit Notepad")
    assert r2 is not None and r2.tool == "app_close" and r2.args == {"query": "Notepad", "force": False}

    r3 = router.route("exit Chrome")
    assert r3 is not None and r3.tool == "app_close" and r3.args == {"query": "Chrome", "force": False}

    r4 = router.route("close this window")
    assert r4 is not None and r4.tool == "app_close" and r4.args == {"query": "active", "force": False}

    r5 = router.route("force close Notepad")
    assert r5 is not None and r5.tool == "app_close" and r5.args == {"query": "Notepad", "force": True}

    # Compound must fall through to Gear 1/2
    assert router.route("close WhatsApp and open Chrome") is None
    # Tab close must fall through to browser control
    assert router.route("close tab") is None


def test_guardrails_app_close_tiers():
    cfg = Config()
    g = Guardrails(cfg)

    d_graceful = g.classify("app_close", {"query": "Notepad", "force": False})
    assert d_graceful.tier == ActionTier.TIER_1_ALLOW

    d_force = g.classify("app_close", {"query": "Notepad", "force": True})
    assert d_force.tier == ActionTier.TIER_2_CONFIRM

    d_win_force = g.classify("window_close", {"hwnd": 1234, "force": True})
    assert d_win_force.tier == ActionTier.TIER_2_CONFIRM


def test_trace_logger_scrubs_secrets_and_base64(tmp_path: Path):
    log_file = tmp_path / "trace.jsonl"
    tl = TraceLogger(log_file=log_file, max_bytes=1024 * 1024, max_backups=2)
    fake_b64 = "A" * 500
    tl.emit(
        component="live",
        event="test",
        trace_id="tr_abc123",
        elapsed_ms=12.34,
        data={
            "jpeg_b64": fake_b64,
            "api_key": "secret-val",
            "msg": "key=AIzaSy1234567890abcdefghijklmno",
            "raw": fake_b64,
        },
    )
    rec = json.loads(log_file.read_text(encoding="utf-8").strip())
    assert rec["trace_id"] == "tr_abc123"
    assert rec["data"]["jpeg_b64"] == "[REDACTED]"
    assert rec["data"]["api_key"] == "[REDACTED]"
    assert "AIzaSy" not in rec["data"]["msg"]
    assert "[SECRET_REDACTED]" in rec["data"]["msg"]
    assert "[BASE64_OMITTED" in rec["data"]["raw"]


def test_trace_logger_rotates(tmp_path: Path):
    log_file = tmp_path / "trace.jsonl"
    tl = TraceLogger(log_file=log_file, max_bytes=200, max_backups=2)
    for i in range(10):
        tl.emit(component="test", event=f"ev_{i}", data={"payload": "x" * 60})
    assert log_file.exists()
    assert log_file.with_suffix(".jsonl.1").exists()


def test_live_session_1008_clears_resume_handle_and_backoff():
    cfg = Config()
    mgr = LiveSessionManager(cfg, MagicMock())
    mgr._resume_handle = "handle_old"

    exc_1008 = RuntimeError("1008 Session closed due to client inactivity")
    assert mgr._should_clear_resume_handle(exc_1008, session_age_s=60.0) is True

    # Immediate disconnect (<2s) clears stale handle
    exc_drop = ConnectionError("socket dropped")
    assert mgr._should_clear_resume_handle(exc_drop, session_age_s=0.8) is True

    # Normal mid-session drop keeps handle for resumption
    assert mgr._should_clear_resume_handle(exc_drop, session_age_s=25.0) is False

    assert mgr._compute_backoff_s(1) == 0.5
    assert mgr._compute_backoff_s(2) == 1.0
    assert mgr._compute_backoff_s(3) == 2.0
    assert mgr._compute_backoff_s(4) == 5.0
    assert mgr._compute_backoff_s(99) == 5.0

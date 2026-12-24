from __future__ import annotations

import argparse
import asyncio
import base64
import ctypes
import logging
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import numpy as np

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from audio_meter import AudioMeter
from brain.grounder import VisionGrounder
from brain.live_session import LiveSessionManager
from brain.planner_sm import PlannerStateMachine
from brain.router import LocalRouter
from brain.tools import ToolExecutor
from config import Config, load_config
from ipc.browser_server import BrowserBridgeServer
from ipc.windriver_client import WinDriverClient
from mcp_bridge.client import McpBridge
from safety.guardrails import Guardrails
from telemetry import SessionAuditLogger, new_trace_id, trace_event, trace_scope
from voice.audio_stream import AudioStreamManager
from voice.vad_stt import LocalVoicePipeline, UtteranceResult
from voice.wake_ack import WakeAckPlayer
from voice.wake_word import WakeMatch, WakeWordEngine

logger = logging.getLogger("winskydive.daemon")


class AgentHub:
    """
    Unified v1.0 event hub bridging:
      - WinDriver WPF PillWindow + OverlayWindow + InputHooks push events
      - BrowserBridgeServer (:18790)
      - VoiceController: Mode A 'local' (CPU Silero VAD + sherpa-onnx) | Mode B 'live' (gemini-live-1 Audio + Screen)
      - Gear 0 (LocalRouter) -> Gear 1 (gemini-live-1) -> Gear 2 (gemini-3.8-flash PlannerSM)
    """

    def __init__(self, config: Config, *, cli_confirm_fallback: bool = False) -> None:
        self.config = config
        self.cli_confirm_fallback = cli_confirm_fallback
        self.guardrails = Guardrails(config)
        self.router = LocalRouter(config)
        self.audit = SessionAuditLogger()

        # Live-updatable settings
        self.voice_mode: str = "live" if config.voice_mode_default == "live" else "local"
        self.show_reticles: bool = config.show_reticles
        self.echo_gate: bool = config.voice_echo_gate
        self.edge_glow: bool = False

        self.abort_event = asyncio.Event()
        self.shutdown_event = asyncio.Event()
        self._review_futures: dict[str, asyncio.Future[bool]] = {}
        self._active_task: asyncio.Task[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._live_streaming = False
        self._last_activity_ts: float = time.monotonic()
        self._idle_watch_task: asyncio.Task[None] | None = None
        self.standby_mode: bool = False
        self._mic_meter = AudioMeter(min_interval_ms=28.0)
        self._tts_meter = AudioMeter(min_interval_ms=28.0)
        self._tts_ui_lock = threading.Lock()
        self._tts_speaking_ui = False

        self.audio = AudioStreamManager(
            echo_gate=self.echo_gate,
            on_mic_pcm=self._on_live_mic_pcm,
            on_playback_pcm=self._on_playback_pcm,
        )
        self.wake_ack = WakeAckPlayer()
        self.local_voice = LocalVoicePipeline(
            preset=config.voice_stt_preset,
            on_level=self._on_voice_level_sync,
            on_utterance=self._on_local_utterance_sync,
            on_pcm_frame=self._on_local_pcm_frame,
        )
        self.wake_engine = WakeWordEngine(
            self.local_voice,
            phrases=config.wake_phrases,
            on_wake=self._on_wake_detected_sync,
        )

        self.browser = BrowserBridgeServer(
            host=config.browser_ws_host,
            port=config.browser_ws_port,
            timeout_s=config.rpc_timeout_s,
            on_status=self._on_browser_status,
        )
        self.windriver = WinDriverClient(
            url=config.windriver_ws_url,
            timeout_s=config.rpc_timeout_s,
            on_event=self._on_windriver_event,
        )
        self.grounder = VisionGrounder(config)
        from vision.som_grounder import LazySomGrounder
        self.som_grounder = LazySomGrounder()
        self.mcp_bridge = McpBridge()
        self.planner = PlannerStateMachine(
            config=config,
            windriver=self.windriver,
            browser=self.browser,
            guardrails=self.guardrails,
            on_progress=self._on_planner_progress,
            confirm_cb=self.request_review,
            grounder=self.grounder,
        )
        self.tool_executor = ToolExecutor(
            config=config,
            windriver=self.windriver,
            browser=self.browser,
            guardrails=self.guardrails,
            confirm_cb=lambda summary: self.request_review(summary, ""),
            planner=self.planner,
            grounder=self.grounder,
            mcp_bridge=self.mcp_bridge,
            abort_event=self.abort_event,
            on_frame=self._push_live_frame_bytes,
        )
        self.live = LiveSessionManager(
            config=config,
            tool_executor=self.tool_executor,
            on_text=lambda s: print(s, end="", flush=True),
            on_input_text=lambda s: (
                asyncio.create_task(self._safe_voice_level(0.5, s, "live"))
                if self._loop and self.windriver.is_connected
                else None
            ),
            on_tool=lambda name, res, ms: print(
                f"\n  [Gear 1 {config.gemini_live_model} | tool: {name} | ok={res.get('ok')} | {ms:.0f} ms]"
            ),
            on_audio=self.audio.enqueue_playback,
            on_interrupted=self.audio.flush_playback,
            on_quota_exhausted=self._on_quota_exhausted_sync,
            on_idle_disconnect=self._on_idle_disconnect_sync,
            on_speech_onset=self._on_speech_onset_sync,
            on_activity=self._touch_activity,
        )

    def _touch_activity(self) -> None:
        self._last_activity_ts = time.monotonic()

    def _flush_mic_meter_idle(self) -> None:
        end_frame = self._mic_meter.flush_idle(source="idle")
        if end_frame is not None and self.windriver.is_connected:
            self.windriver.ui_audio_level(end_frame)

    def _on_live_mic_pcm(self, pcm_bytes: bytes, sample_rate: int) -> None:
        if self.standby_mode or not self.windriver.is_connected:
            return
        frame = self._mic_meter.process(pcm_bytes, sample_rate=sample_rate, source="mic", pcm_dtype="int16")
        if frame is not None:
            self.windriver.ui_audio_level(frame)

    def _on_local_pcm_frame(self, samples: np.ndarray, sample_rate: int) -> None:
        if self.standby_mode or not self.windriver.is_connected:
            return
        frame = self._mic_meter.process(samples, sample_rate=sample_rate, source="mic", pcm_dtype="float32")
        if frame is not None:
            self.windriver.ui_audio_level(frame)

    def _schedule_tts_ui_state(self, *, speaking: bool) -> None:
        loop = self._loop
        if loop is None or loop.is_closed() or not self.windriver.is_connected:
            return

        def _apply() -> None:
            if self.shutdown_event.is_set() or not self.windriver.is_connected:
                return
            if speaking:
                asyncio.create_task(
                    self._safe_ui_state(
                        "speaking",
                        "Speaking…",
                        "Live" if self._live_streaming else None,
                    )
                )
            else:
                if self._active_task is not None and not self._active_task.done():
                    return
                if self.standby_mode:
                    asyncio.create_task(self._safe_ui_state("wake_standby", "Say 'Hey Sky'", None))
                elif self._live_streaming:
                    asyncio.create_task(self._safe_ui_state("listening", "Live…", "Live"))
                elif self.local_voice.is_listening:
                    asyncio.create_task(self._safe_ui_state("listening", "", "Local"))
                else:
                    asyncio.create_task(self._safe_ui_state("idle", None, None))

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None

        if running is loop:
            _apply()
        else:
            try:
                loop.call_soon_threadsafe(_apply)
            except RuntimeError:
                pass

    def _on_playback_pcm(self, pcm_bytes: bytes | None, sample_rate: int) -> None:
        if pcm_bytes is None:
            frame = self._tts_meter.flush_idle(source="idle")
            if frame is not None and self.windriver.is_connected:
                self.windriver.ui_audio_level(frame)
            should_transition = False
            with self._tts_ui_lock:
                if self._tts_speaking_ui:
                    self._tts_speaking_ui = False
                    should_transition = True
            if should_transition:
                self._schedule_tts_ui_state(speaking=False)
            return

        should_transition = False
        with self._tts_ui_lock:
            if not self._tts_speaking_ui:
                self._tts_speaking_ui = True
                should_transition = True
        if should_transition:
            self._schedule_tts_ui_state(speaking=True)

        frame = self._tts_meter.process(pcm_bytes, sample_rate=sample_rate, source="tts", pcm_dtype="int16")
        if frame is not None and self.windriver.is_connected:
            self.windriver.ui_audio_level(frame)

    async def _push_live_frame_bytes(self, jpeg_bytes: bytes) -> None:
        if self.live.is_live_active and jpeg_bytes:
            await self.live.send_video_frame(jpeg_bytes)

    def _on_speech_onset_sync(self) -> None:
        self._touch_activity()
        if self._loop and self.windriver.is_connected and self.live.is_live_active:
            asyncio.create_task(self._push_fresh_screen_frame())

    async def _push_fresh_screen_frame(self) -> None:
        try:
            cap = await self.windriver.screen_capture_state(max_width=1024, quality=60, include_image=True)
            if cap and not cap.get("redacted") and cap.get("jpeg_b64"):
                await self.live.send_video_frame(base64.b64decode(cap["jpeg_b64"]))
        except Exception:
            pass

    def _on_quota_exhausted_sync(self, err: str) -> None:
        self._live_streaming = False
        if self._loop:
            asyncio.create_task(self._safe_ui_state("error", "Gemini quota reached — click mic or Retry later", "Live"))

    def _on_idle_disconnect_sync(self) -> None:
        if self._loop and self._live_streaming:
            asyncio.create_task(self.enter_wake_standby(reason="idle_1008"))

    def _on_wake_detected_sync(self, match: WakeMatch, decode_ms: float) -> None:
        if not self._loop:
            return
        self._loop.call_soon_threadsafe(
            lambda: asyncio.create_task(self._handle_wake(match, decode_ms))
        )

    async def _handle_wake(self, match: WakeMatch, decode_ms: float) -> None:
        with trace_scope() as tid:
            trace_event(
                "wake",
                "detected",
                trace_id=tid,
                elapsed_ms=decode_ms,
                data={"phrase": match.phrase, "remainder": match.remainder[:120]},
            )
            self.wake_engine.stop()
            self.standby_mode = False
            self._touch_activity()

            # 1. Play cached local "Yes, sir." immediately (< 10 ms, $0 tokens)
            summon_ctx = getattr(self, "_last_summon_context", None)
            self._last_summon_context = None
            if summon_ctx and not summon_ctx.get("redacted"):
                trace_event("daemon", "summon_context_consumed", data={"process": summon_ctx.get("process", "")})
            pcm = self.wake_ack.get_pcm_bytes()
            if pcm:
                self.audio.start(self._loop)
                self.audio.enqueue_playback(pcm)

            # 2. Summon context snapshot (non-blocking <= 400ms timeout)
            if self.windriver.is_connected:
                try:
                    summon = await asyncio.wait_for(self.windriver.context_summon_snapshot(), timeout=0.4)
                    self._last_summon_context = summon
                except Exception:
                    self._last_summon_context = None

            # 3. If user spoke an inline command ("Hey Sky, open WhatsApp"), run it immediately!
            if match.remainder:
                local = self.router.route(match.remainder)
                if local is not None:
                    await self.handle_command(match.remainder)
                    if self.config.wake_word_enabled and not self._live_streaming:
                        await self.enter_wake_standby(reason="post_inline_gear0")
                    return

            # 3. Connect/resume Gemini Live + screen stream in parallel while "Yes, sir." plays
            self.live.clear_quota_pause()
            await self.start_live_mode()
            if match.remainder:
                self.submit_command_background(match.remainder)

    async def enter_wake_standby(self, reason: str = "idle_sleep") -> None:
        trace_event("daemon", "enter_wake_standby", data={"reason": reason})
        if hasattr(self, "som_grounder"):
            self.som_grounder.unload()
        if self._live_streaming:
            self._live_streaming = False
            self.audio.stop()
            try:
                if self.windriver.is_connected:
                    await self.windriver.screen_stop_stream()
            except Exception:
                pass
            await self.live.close()
        self.standby_mode = True
        self._flush_mic_meter_idle()
        if self.config.wake_word_enabled:
            try:
                self.wake_engine.start()
            except Exception as exc:
                logger.warning("Wake engine could not start: %s", exc)
        await self._safe_ui_state("wake_standby", "Say 'Hey Sky'", None)
        await self._push_status()

    async def start_live_mode(self) -> None:
        if not self.config.gemini_api_key:
            await self._safe_ui_state("error", "Set GEMINI_API_KEY for Skydive Live", "Live")
            return
        self.standby_mode = False
        self.wake_engine.stop()
        self._mic_meter.reset()
        self._live_streaming = True
        self._touch_activity()
        self.audio.set_muted(False)
        self.audio.start(self._loop)
        self.live.start_full_duplex(self.audio.uplink_queue)
        await self._safe_ui_state("listening", "Live…", "Live")
        try:
            await self.windriver.screen_start_stream(max_fps=1.0, max_width=1024, quality=60)
        except Exception as exc:
            logger.warning("Could not start screen stream: %s", exc)
        asyncio.create_task(self._push_fresh_screen_frame())
        await self._push_status()
        if not self._idle_watch_task or self._idle_watch_task.done():
            self._idle_watch_task = asyncio.create_task(self._idle_sleep_watchdog(), name="idle-sleep-watchdog")

    async def _idle_sleep_watchdog(self) -> None:
        while self._live_streaming and not self.shutdown_event.is_set():
            await asyncio.sleep(1.0)
            idle_s = time.monotonic() - self._last_activity_ts
            has_active_cmd = self._active_task is not None and not self._active_task.done()
            has_active_tools = bool(self.live._tool_tasks)
            if idle_s >= self.config.idle_sleep_seconds and not has_active_cmd and not has_active_tools and not self.live._vad_gate.in_speech:
                logger.info("Idle for %.1fs (>= %.1fs); dropping to wake standby.", idle_s, self.config.idle_sleep_seconds)
                await self.enter_wake_standby(reason="idle_sleep_timeout")
                return

    def _on_browser_status(self, connected: bool, info: dict[str, Any]) -> None:
        state = "Connected" if connected else "Disconnected"
        ver = info.get("version", "")
        print(f"\n[BrowserExt: {state}{' v' + ver if ver else ''}]")
        if self._loop:
            asyncio.run_coroutine_threadsafe(self._push_status(), self._loop)

    def _on_voice_level_sync(self, rms: float, partial_text: str | None) -> None:
        if self._loop and self.windriver.is_connected:
            asyncio.run_coroutine_threadsafe(
                self._safe_voice_level(rms, partial_text, self.voice_mode),
                self._loop,
            )

    def _on_local_utterance_sync(self, utt: UtteranceResult) -> None:
        logger.info("Local STT utterance: %r (decode_ms=%.1f, spec=%s)", utt.text, utt.decode_ms, utt.used_speculative)
        if self._loop and utt.text.strip():
            self._loop.call_soon_threadsafe(self.local_voice.stop_mic)
            self._loop.call_soon_threadsafe(self._flush_mic_meter_idle)
            self._loop.call_soon_threadsafe(self.submit_command_background, utt.text.strip())

    def _on_windriver_event(self, event: str, data: dict[str, Any]) -> None:
        if event == "ui.command":
            text = str(data.get("text") or "").strip()
            if text:
                logger.info("Pill command received: %s", text)
                self.submit_command_background(text)
        elif event == "ui.review_decision":
            review_id = str(data.get("review_id") or "")
            approved = bool(data.get("approved"))
            trace_event("ui", "review_decision", data={"review_id": review_id, "approved": approved})
            if approved and self.windriver.is_connected:
                asyncio.create_task(self._safe_grace_window(1000))
            if self.windriver.is_connected:
                asyncio.create_task(self._safe_overlay_clear())
            fut = self._review_futures.pop(review_id, None)
            if fut and not fut.done():
                fut.set_result(approved)
        elif event == "ui.button_click":
            with trace_scope():
                trace_event("ui", "button_click", data=data)
        elif event == "driver.log":
            payload = data.get("payload") if isinstance(data.get("payload"), dict) else {}
            fwd_tid = str(payload.get("trace_id") or data.get("trace_id") or "sys")
            trace_event(
                "windriver",
                str(data.get("event_name") or data.get("event") or data.get("category") or "log"),
                level=str(data.get("level") or "INFO"),
                trace_id=fwd_tid,
                data={"msg": str(payload.get("message") or data.get("message") or "")[:600]},
            )
        elif event == "ui.voice_toggle":
            asyncio.create_task(self.toggle_voice())
        elif event == "memory.clear":
            from memory.procedural_store import ProceduralStore
            ProceduralStore().clear_all()
            trace_event("memory", "cleared", data={"source": "ui"})
        elif event == "ui.settings_changed":
            self.apply_settings(data)
            asyncio.create_task(self._push_status())
        elif event == "screen.frame":
            self.handle_screen_frame(data)
        elif event == "user.interrupt":
            reason = str(data.get("reason") or "user_input")
            logger.warning("User interrupt received (%s)", reason)
            self.abort_event.set()
            with self._tts_ui_lock:
                self._tts_speaking_ui = False
            self.audio.flush_playback()
            for rid, fut in list(self._review_futures.items()):
                self._review_futures.pop(rid, None)
                if not fut.done():
                    fut.set_result(False)
            asyncio.create_task(self._safe_overlay_clear())
            asyncio.create_task(self._safe_ui_state("idle", "Paused — you took control", None))
        elif event == "driver.shutdown":
            reason = str(data.get("reason") or "user_quit")
            logger.info("WinDriver requested clean shutdown (%s)", reason)
            self.abort_event.set()
            self.shutdown_event.set()
        elif event == "user.abort":
            source = str(data.get("source") or "unknown")
            logger.warning("Abort received from %s", source)
            self.abort_event.set()
            with self._tts_ui_lock:
                self._tts_speaking_ui = False
            self.audio.flush_playback()
            for rid, fut in list(self._review_futures.items()):
                self._review_futures.pop(rid, None)
                if not fut.done():
                    fut.set_result(False)
            asyncio.create_task(self.stop_voice())
            asyncio.create_task(self._safe_overlay_clear())
            asyncio.create_task(self._safe_ui_state("idle", "Aborted", None))

    def apply_settings(self, data: dict[str, Any]) -> None:
        if data.get("voice_mode") in ("local", "live"):
            self.voice_mode = str(data["voice_mode"])
        if isinstance(data.get("show_reticles"), bool):
            self.show_reticles = data["show_reticles"]
        if isinstance(data.get("echo_gate"), bool):
            self.echo_gate = data["echo_gate"]
            self.audio.echo_gate = self.echo_gate
        if isinstance(data.get("edge_glow"), bool):
            self.edge_glow = data["edge_glow"]
        if isinstance(data.get("enable_som"), bool) and hasattr(self, "som_grounder"):
            self.som_grounder.enabled = data["enable_som"]
            if not data["enable_som"]:
                self.som_grounder.unload()

    def handle_screen_frame(self, data: dict[str, Any]) -> None:
        """Forward only non-redacted screen frames to active gemini-live-1 session."""
        if data.get("redacted"):
            logger.info("Privacy Shield: dropped redacted screen.frame (%s)", data.get("process"))
            return
        b64 = data.get("jpeg_b64")
        if not b64 or not self.live.is_live_active:
            return
        try:
            jpeg_bytes = base64.b64decode(b64)
            asyncio.create_task(self.live.send_video_frame(jpeg_bytes))
        except Exception as exc:
            logger.warning("Failed to forward screen.frame: %s", exc)

    async def toggle_voice(self) -> None:
        if self.local_voice.is_listening or self._live_streaming:
            await self.stop_voice()
            return

        if self.voice_mode == "live":
            self.live.clear_quota_pause()
            await self.start_live_mode()
        else:
            try:
                self.standby_mode = False
                self.wake_engine.stop()
                if not self.local_voice.is_ready:
                    await self._safe_ui_state("thinking", "Loading CPU voice model…", "Voice")
                    await asyncio.to_thread(self.local_voice.load_models)
                self._mic_meter.reset()
                self.local_voice.start_mic()
                await self._safe_ui_state("listening", "", "Local")
                await self._push_status()
            except Exception as exc:
                logger.error("Failed to start local voice: %s", exc)
                await self._safe_ui_state("error", f"Voice error: {str(exc)[:40]}", "Voice")

    async def stop_voice(self) -> None:
        self.local_voice.stop_mic()
        self._flush_mic_meter_idle()
        with self._tts_ui_lock:
            self._tts_speaking_ui = False
        if self._live_streaming:
            self._live_streaming = False
            self.audio.stop()
            try:
                if self.windriver.is_connected:
                    await self.windriver.screen_stop_stream()
            except Exception:
                pass
        await self._safe_ui_state("idle", None, None)
        await self._push_status()

    async def _push_status(self) -> None:
        if not self.windriver.is_connected:
            return
        try:
            await self.windriver.ui_update_status(
                browser_connected=self.browser.is_connected,
                voice_ready=self.local_voice.is_ready,
                voice_mode=self.voice_mode,
                live_active=self._live_streaming,
                show_reticles=self.show_reticles,
                echo_gate=self.echo_gate,
            )
        except Exception:
            pass

    async def _safe_voice_level(self, rms: float, partial_text: str | None, mode: str) -> None:
        if not self.windriver.is_connected:
            return
        try:
            await self.windriver.ui_set_voice_level(rms, partial_text, mode)
        except Exception:
            pass

    async def _on_planner_progress(self, status_text: str) -> None:
        await self._safe_ui_state("thinking", status_text, "Gear 2")

    async def _safe_ui_state(self, state: str, status_text: str | None = None, gear: str | None = None) -> None:
        if not self.windriver.is_connected:
            return
        try:
            await self.windriver.ui_set_state(state, status_text=status_text, gear=gear)
        except Exception:
            pass

    async def _safe_overlay_clear(self) -> None:
        if not self.windriver.is_connected:
            return
        try:
            await self.windriver.overlay_clear()
        except Exception:
            pass

    async def _safe_edge_glow(self, active: bool) -> None:
        if not self.windriver.is_connected or not getattr(self, "edge_glow", True):
            return
        try:
            await self.windriver.overlay_edge_glow(active)
        except Exception:
            pass

    async def handle_local_voice_fallback(self, text: str) -> dict[str, Any]:
        """Fallback path when Gemini Live trips 1011 quota circuit breaker."""
        local = self.router.route(text)
        if local is not None:
            res = await self.tool_executor.execute(local.tool, local.args)
            trace_event("voice", "local_fallback_gear0", data={"tool": local.tool, "ok": res.get("ok")})
            return res
        return {"ok": False, "error": "LOCAL_FALLBACK_NO_ROUTE", "text": text}

    async def _safe_grace_window(self, duration_ms: int = 1000) -> None:
        if not self.windriver.is_connected:
            return
        try:
            await self.windriver.input_set_grace_window(duration_ms)
        except Exception:
            pass

    async def request_review(self, summary: str, detail: str = "", *, timeout_s: float = 60.0) -> bool:
        review_id = f"rev_{uuid.uuid4().hex[:8]}"
        if self.windriver.is_connected:
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[bool] = loop.create_future()
            self._review_futures[review_id] = fut
            try:
                res = await self.windriver.ui_show_review(review_id, summary, detail or None, tier=2)
                if res.get("shown"):
                    return await asyncio.wait_for(fut, timeout=timeout_s)
            except asyncio.TimeoutError:
                self._review_futures.pop(review_id, None)
                logger.warning("Tier 2 review timed out after %.0fs (%s)", timeout_s, summary)
                try:
                    await self.windriver.ui_hide_review(review_id)
                except Exception:
                    pass
                await self._safe_ui_state("idle", "Review timed out", None)
                return False
            except Exception as exc:
                self._review_futures.pop(review_id, None)
                logger.warning("WPF review sheet failed (%s: %s); falling back.", type(exc).__name__, exc)

        if self.cli_confirm_fallback:
            loop = asyncio.get_running_loop()
            ans = await loop.run_in_executor(
                None,
                lambda: input(f"\n[Tier 2 Confirm] {summary} — Allow once? (y/N): "),
            )
            return ans.strip().lower() in ("y", "yes")
        return False

    def submit_command_background(self, text: str) -> None:
        if self._active_task and not self._active_task.done():
            self.abort_event.set()
            self._active_task.cancel()
        self._active_task = asyncio.create_task(self.handle_command(text), name="hub-command")

    async def handle_command(self, user_text: str) -> None:
        self.abort_event.clear()
        self._touch_activity()
        with trace_scope() as trace_id:
            t0 = time.perf_counter()
            trace_event("agent", "command_received", trace_id=trace_id, data={"text": user_text[:240]})

            local = self.router.route(user_text)
            if local is not None:
                await self._safe_ui_state("thinking", local.description, "Gear 0")
                res = await self.tool_executor.execute(local.tool, local.args)
                elapsed_ms = (time.perf_counter() - t0) * 1000
                print(f"[Gear 0 Local | {local.tool} | {elapsed_ms:.0f} ms] ok={res.get('ok')}")
                if res.get("ok"):
                    print(f"  {res.get('result')}")
                    self.audit.log(gear="0", command=user_text, tools=[local.tool], elapsed_ms=elapsed_ms, status="ok", trace_id=trace_id)
                    trace_event("gear0", "command_done", trace_id=trace_id, elapsed_ms=elapsed_ms, data={"tool": local.tool, "ok": True})
                    await self._safe_ui_state("idle", None, None)
                else:
                    err_msg = str(res.get("error") or "Error")
                    print(f"  ERROR: {err_msg} {res.get('message', '')}")
                    self.audit.log(
                        gear="0",
                        command=user_text,
                        tools=[local.tool],
                        elapsed_ms=elapsed_ms,
                        status="blocked" if "BLOCKED_" in err_msg else "error",
                        error=err_msg,
                        redacted="BLOCKED_PRIVACY" in err_msg,
                        trace_id=trace_id,
                    )
                    trace_event("gear0", "command_error", level="WARN", trace_id=trace_id, elapsed_ms=elapsed_ms, data={"tool": local.tool, "error": err_msg})
                    await self._safe_ui_state("error", err_msg, "Gear 0")
                return

            if not self.config.gemini_api_key:
                msg = "Set GEMINI_API_KEY in .env to run Gear 1/2 goals."
                print(f"[Gear 1 Unavailable] {msg}")
                await self._safe_ui_state("error", msg, "Gear 1")
                return

            try:
                await self._safe_ui_state("thinking", user_text[:48], "Gear 1")
                print(f"[Gear 1 {self.config.gemini_live_model}] ", end="", flush=True)
                await self.live.run_turn(user_text)
                elapsed_ms = (time.perf_counter() - t0) * 1000
                print(f"\n[Gear 1 Done | {elapsed_ms:.0f} ms]")
                self.audit.log(gear="1", command=user_text, elapsed_ms=elapsed_ms, status="ok", trace_id=trace_id)
                trace_event("gear1", "command_done", trace_id=trace_id, elapsed_ms=elapsed_ms, data={"ok": True})
                await self._safe_ui_state("idle", None, None)
            except Exception as exc:
                logger.exception("Command execution failed")
                elapsed_ms = (time.perf_counter() - t0) * 1000
                self.audit.log(gear="1", command=user_text, elapsed_ms=elapsed_ms, status="error", error=str(exc), trace_id=trace_id)
                trace_event("gear1", "command_error", level="ERROR", trace_id=trace_id, elapsed_ms=elapsed_ms, data={"error": str(exc)[:300]})
                print(f"\n[Gear 1 Error] {exc}")
                await self._safe_ui_state("error", str(exc)[:60], "Gear 1")

    async def start(self) -> str:
        self._loop = asyncio.get_running_loop()
        mcp_count = await self.mcp_bridge.load_and_start()
        if mcp_count:
            logger.info("Loaded %d MCP tool(s) from mcp_servers.json", mcp_count)
        await self.browser.start()
        try:
            await self.windriver.connect(timeout_s=3.0)
            ping = await self.windriver.ping()
            await self._push_status()
            return f"OK | {ping.get('indexed_apps', 0)} apps indexed | {ping.get('dpi_mode', '')}"
        except Exception as exc:
            return f"Offline ({exc})"

    async def stop(self) -> None:
        await self.stop_voice()
        if self._active_task and not self._active_task.done():
            self.abort_event.set()
            self._active_task.cancel()
        await self.mcp_bridge.close_all()
        await self.live.close()
        await self.windriver.close()
        await self.browser.stop()


def is_pid_alive(pid: int) -> bool:
    """Zero-dep Win32 check via OpenProcess + GetExitCodeProcess (STILL_ACTIVE=259)."""
    if pid <= 0:
        return False
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return False
    try:
        code = ctypes.c_ulong(0)
        ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        return bool(ok) and code.value == STILL_ACTIVE
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


async def watch_parent_pid(parent_pid: int, shutdown_event: asyncio.Event, interval_s: float = 1.5) -> None:
    while not shutdown_event.is_set():
        if not is_pid_alive(parent_pid):
            logger.warning("Parent WinDriver PID %d exited; shutting down daemon cleanly.", parent_pid)
            shutdown_event.set()
            return
        await asyncio.sleep(interval_s)


async def main() -> int:
    parser = argparse.ArgumentParser(description="WinSkydive Daemon")
    parser.add_argument("--parent-pid", type=int, default=0, help="Exit cleanly if parent WinDriver PID terminates")
    args = parser.parse_args()

    log_dir = Path.home() / "AppData" / "Local" / "WinSkydive" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[logging.FileHandler(log_dir / "daemon_boot.log", encoding="utf-8")],
    )
    config = load_config()
    hub = AgentHub(config, cli_confirm_fallback=False)
    try:
        wd_status = await hub.start()
    except OSError as exc:
        logger.warning("Another daemon instance appears to be running on :%d (%s)", config.browser_ws_port, exc)
        return 0

    watchdog: asyncio.Task[None] | None = None
    if args.parent_pid > 0:
        watchdog = asyncio.create_task(watch_parent_pid(args.parent_pid, hub.shutdown_event), name="parent-watchdog")
        logger.info("Parent-PID watchdog armed for WinDriver PID %d", args.parent_pid)

    logger.info("Sky is the Limit v3.3.2 daemon ready | WinDriver=%s | port=%d", wd_status, hub.browser.port)
    try:
        await hub.shutdown_event.wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        if watchdog and not watchdog.done():
            watchdog.cancel()
        await hub.stop()
        logger.info("WinSkydive daemon exited cleanly.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

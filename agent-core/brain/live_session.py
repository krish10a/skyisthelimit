from __future__ import annotations

import asyncio
import collections
import logging
import os
import time
from pathlib import Path
from typing import Callable

import numpy as np
from google import genai
from google.genai import types

from brain.tools import ToolExecutor, build_function_declarations
from config import Config
from telemetry import trace_event

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
CHUNK_BYTES_20MS = 640  # 320 samples * 2 bytes (int16)
PREROLL_CHUNKS = 16     # 16 * 20 ms = 320 ms rolling pre-roll

_RECONNECT_BACKOFFS = (0.5, 1.0, 2.0, 5.0)
_MAX_BACKOFF_S = 15.0

_QUOTA_PATTERNS = (
    "1011",
    "exceeded your current quota",
    "quota",
    "billing",
    "resource_exhausted",
    "429",
)

_SILENT_INSPECTION_TOOLS = frozenset({
    "uia_snapshot",
    "browser_dom_snapshot",
    "browser_wait_ready",
    "ocr_scan",
    "ocr_find_text",
    "window_list",
    "window_get_foreground",
    "fs_list",
    "fs_find",
})


def is_quota_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    if code == 1011:
        return True
    msg = str(exc).lower()
    return any(p in msg for p in _QUOTA_PATTERNS)


def is_clean_close_1000(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    if code == 1000:
        return True
    msg = str(exc).lower()
    return "1000 none" in msg or "connectionclosedok" in type(exc).__name__.lower()


def is_inactivity_1008(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    msg = str(exc).lower()
    return code == 1008 or ("1008" in msg and "inactivity" in msg)


def choose_tool_scheduling(tool_name: str, result: dict) -> str:
    if not result.get("ok"):
        return "INTERRUPT"
    inner = result.get("result")
    if isinstance(inner, dict) and inner.get("verified_effect") is False:
        return "INTERRUPT"
    if tool_name in _SILENT_INSPECTION_TOOLS:
        return "SILENT"
    return "WHEN_IDLE"


SYSTEM_INSTRUCTION = """You are Sky is the Limit, a fast, autonomous Windows 11 desktop copilot.
- Chain tools autonomously without asking the user to click intermediate icons or confirm simple navigation.
- STRICT TRUTH RULE: NEVER claim an action succeeded unless the tool response confirms verified_effect=true (or status="closed"/"launched"/"focused"). If verified_effect=false or status="no_effect", immediately acknowledge it didn't take effect and escalate to the next rung (uia_act -> ocr_find_text + input_click_phys -> vision_click -> delegate_complex_task).
- WINDOWS SETTINGS RULE: To open any Windows 11 Settings page (e.g., Display scale, Wi-Fi, Sound, Bluetooth), call win_settings_open(uri="display"|"wifi"|"sound"|...) directly instead of clicking through Settings menus.
- MULTI-STEP ORDERING RULE: For compound UI goals (e.g., "open WhatsApp and open the first chat"), ALWAYS complete Step 1 (app_launch_or_focus) and confirm it is foreground BEFORE calling uia_snapshot or vision_click for Step 2.
- USER-CORRECTION RETRY RULE: If the user says "you didn't do that", "try again", "wrong one", or "it didn't work", NEVER claim it was already done—immediately inspect the fresh screen/UIA and retry using a DIFFERENT rung than the one that failed.
- FOLDER/FILE RULE: Use fs_find / fs_list for folders or files (e.g., "Sem 5 study")—never blindly pass a folder name to app_launch_or_focus.
- For browser goals like "open Gemini in a new tab and ask it X":
  1. Call browser_open_tab(url="https://gemini.google.com/app", wait_for_load=true)
  2. Call browser_wait_ready(tab_id=...)
  3. Call browser_dom_snapshot(tab_id=...)
  4. Find the prompt textbox ref and call browser_act(tab_id=..., ref=..., action="type", text="X", enter=true)
  5. Confirm the action result concisely in 1-2 short sentences.
- For desktop apps (e.g., WhatsApp, VS Code, Chrome, Notepad), call app_launch_or_focus.
- To close any application or window, ALWAYS call app_close(query=...) directly. Never use Alt+F4 or try to click the window X button unless app_close explicitly reports a save dialog you need to interact with.
- Never guess screen coordinates. If a tool returns an error, report it clearly and suggest the fix."""


def build_live_client(config: Config) -> genai.Client:
    """Create a GenAI client pinned strictly to api_version='v1beta' (required for Live API)."""
    if not config.gemini_api_key:
        raise ValueError("GEMINI_API_KEY is missing. Copy .env.example to .env and add your key.")
    return genai.Client(
        api_key=config.gemini_api_key,
        http_options={"api_version": "v1beta"},
    )


def build_live_config(
    mcp_bridge: object | None = None,
    resume_handle: str | None = None,
) -> types.LiveConnectConfig:
    """
    Build v2.0.0 LiveConnectConfig:
      - UPPERCASE thinking_level='MINIMAL' (never thinking_budget, never proactive_audio=False)
      - Real-time input & output audio transcription
      - Session resumption handle + sliding-window context compression
      - Official Hybrid VAD realtime_input_config (prefix_padding_ms=300, silence_duration_ms=420)
    """
    return types.LiveConnectConfig(
        response_modalities=[types.Modality.AUDIO],
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        thinking_config=types.ThinkingConfig(thinking_level="MINIMAL"),
        session_resumption=types.SessionResumptionConfig(handle=resume_handle),
        context_window_compression=types.ContextWindowCompressionConfig(
            sliding_window=types.SlidingWindow()
        ),
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(
                disabled=False,
                start_of_speech_sensitivity=types.StartSensitivity.START_SENSITIVITY_HIGH,
                end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_HIGH,
                prefix_padding_ms=300,
                silence_duration_ms=750,
            )
        ),
        system_instruction=types.Content(
            parts=[types.Part.from_text(text=SYSTEM_INSTRUCTION)]
        ),
        tools=[types.Tool(function_declarations=build_function_declarations(mcp_bridge))],
    )


class HybridVadGate:
    """
    Local Hybrid VAD gate for zero-silence-waste uplink:
      - Maintains a 320 ms rolling pre-roll ring buffer of raw mic audio.
      - Never emits silence while idle.
      - On speech onset: flushes pre-roll + streams live PCM chunks immediately.
      - On end-of-speech (~280 ms silence after speech): emits audio_stream_end=True once!
    """

    def __init__(
        self,
        *,
        speech_threshold_rms: float = 0.02,
        end_silence_frames: int = 26,  # 26 * 20 ms = 520 ms (won't chop commas/breaths)
        preroll_chunks: int = PREROLL_CHUNKS,
    ) -> None:
        self.speech_threshold_rms = speech_threshold_rms
        self.end_silence_frames = end_silence_frames
        self._preroll: collections.deque[bytes] = collections.deque(maxlen=preroll_chunks)
        self._in_speech = False
        self._silent_frames = 0

    @property
    def in_speech(self) -> bool:
        return self._in_speech

    def process(self, pcm_16k_int16: bytes, is_speech_override: bool | None = None) -> tuple[list[bytes], bool]:
        """Returns (chunks_to_send, emit_stream_end)."""
        if not pcm_16k_int16:
            return [], False

        if is_speech_override is not None:
            is_speech = is_speech_override
        else:
            arr = np.frombuffer(pcm_16k_int16, dtype=np.int16).astype(np.float32) / 32768.0
            rms = float(np.sqrt(np.mean(np.square(arr)))) if arr.size > 0 else 0.0
            is_speech = rms >= self.speech_threshold_rms

        if is_speech:
            self._silent_frames = 0
            if not self._in_speech:
                self._in_speech = True
                chunks = list(self._preroll)
                self._preroll.clear()
                chunks.append(pcm_16k_int16)
                return chunks, False
            return [pcm_16k_int16], False

        if self._in_speech:
            self._silent_frames += 1
            if self._silent_frames >= self.end_silence_frames:
                self._in_speech = False
                self._silent_frames = 0
                return [pcm_16k_int16], True
            return [pcm_16k_int16], False

        # Idle: store in rolling pre-roll, emit ZERO packets.
        self._preroll.append(pcm_16k_int16)
        return [], False

    def force_end(self) -> bool:
        if self._in_speech:
            self._in_speech = False
            self._silent_frames = 0
            return True
        return False


class LiveSessionManager:
    """
    Gear 1 gemini-live-1 Always-Live Full-Duplex Session (v2.0.0):
      - Concurrent continuous _receive_loop + _audio_uplink_loop + _video_uplink_loop
      - Session resumption handle capture + transparent GoAway/1011 reconnect
      - Real-time input_transcription & output_transcription callbacks
      - NON_BLOCKING tool dispatch + tool_call_cancellation support
      - Hybrid VAD (320 ms pre-roll + instant audio_stream_end=True)
    """

    def __init__(
        self,
        config: Config,
        tool_executor: ToolExecutor,
        on_text: Callable[[str], None] | None = None,
        on_input_text: Callable[[str], None] | None = None,
        on_tool: Callable[[str, dict, float], None] | None = None,
        on_audio: Callable[[bytes], None] | None = None,
        on_interrupted: Callable[[], None] | None = None,
        on_quota_exhausted: Callable[[str], None] | None = None,
        on_idle_disconnect: Callable[[], None] | None = None,
        on_speech_onset: Callable[[], None] | None = None,
        on_activity: Callable[[], None] | None = None,
    ) -> None:
        self.config = config
        self.tool_executor = tool_executor
        self.on_text = on_text or (lambda s: print(s, end="", flush=True))
        self.on_input_text = on_input_text
        self.on_tool = on_tool or (lambda name, res, ms: None)
        self.on_audio = on_audio
        self.on_interrupted = on_interrupted
        self.on_quota_exhausted = on_quota_exhausted
        self.on_idle_disconnect = on_idle_disconnect
        self.on_speech_onset = on_speech_onset
        self.on_activity = on_activity

        self._client: genai.Client | None = None
        self._session_cm: object | None = None
        self._active_session: object | None = None
        self._resume_handle: str | None = None
        self._connected_at: float = 0.0
        self._turn_lock = asyncio.Lock()

        # Quota circuit breaker state
        self.quota_paused: bool = False
        self.quota_paused_at: float = 0.0
        self.quota_cooldown_s: float = 300.0
        self.last_quota_error: str = ""

        # Turn metrics for trace waterfall
        self._turn_start_ts: float = 0.0
        self._speech_start_ts: float = 0.0
        self._turn_tools: list[str] = []
        self._turn_verified: list[bool | None] = []

        # Full-duplex state
        self._stop_event = asyncio.Event()
        self._duplex_task: asyncio.Task[None] | None = None
        self._tool_tasks: dict[str, asyncio.Task[None]] = {}
        self._video_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=4)
        eos_frames = max(1, int(round(config.vad_eos_ms / 20.0)))
        self._vad_gate = HybridVadGate(end_silence_frames=eos_frames)
        self._last_eos_ts: float = 0.0
        self.last_post_eos_ttfa_ms: float | None = None

    @property
    def is_live_active(self) -> bool:
        return self._active_session is not None

    @property
    def resume_handle(self) -> str | None:
        return self._resume_handle

    async def ensure_connected(self) -> object:
        if self._active_session is not None:
            return self._active_session
        if self._client is None:
            self._client = build_live_client(self.config)
        live_cfg = build_live_config(
            getattr(self.tool_executor, "mcp_bridge", None),
            resume_handle=self._resume_handle,
        )
        t0 = time.perf_counter()
        cm = self._client.aio.live.connect(model=self.config.gemini_live_model, config=live_cfg)
        session = await asyncio.wait_for(cm.__aenter__(), timeout=self.config.live_connect_timeout_s)
        self._session_cm = cm
        self._active_session = session
        self._connected_at = time.perf_counter()
        elapsed_ms = (self._connected_at - t0) * 1000.0
        logger.info("Connected Gemini Live session (%s, resumed=%s, %.0fms)", self.config.gemini_live_model, bool(self._resume_handle), elapsed_ms)
        trace_event(
            "live",
            "connected",
            elapsed_ms=elapsed_ms,
            data={"model": self.config.gemini_live_model, "resumed": bool(self._resume_handle)},
        )
        return session

    def _should_clear_resume_handle(self, exc: Exception, session_age_s: float) -> bool:
        """Clear stale resumption handle on 1008 or immediate disconnect (< 2s)."""
        msg = str(exc).lower()
        code = getattr(exc, "code", None)
        if code == 1008 or "1008" in msg or "policy" in msg or "inactivity" in msg:
            return True
        if session_age_s < 2.0 and self._resume_handle:
            return True
        return False

    def _compute_backoff_s(self, consecutive_failures: int) -> float:
        idx = min(max(0, consecutive_failures - 1), len(_RECONNECT_BACKOFFS) - 1)
        return min(_MAX_BACKOFF_S, _RECONNECT_BACKOFFS[idx])

    async def _reset_session(self, exc: Exception | None = None) -> float:
        """Safely tear down active session and clear stale resume handle if needed. Returns session age in seconds."""
        age_s = (time.perf_counter() - self._connected_at) if self._connected_at > 0 else 999.0
        if exc is not None and self._should_clear_resume_handle(exc, age_s):
            logger.info("Clearing stale Gemini Live resume handle (reason=%s, age=%.2fs)", type(exc).__name__, age_s)
            trace_event("live", "resume_handle_cleared", level="WARN", data={"reason": str(exc)[:180], "age_s": round(age_s, 2)})
            self._resume_handle = None

        cm = self._session_cm
        self._session_cm = None
        self._active_session = None
        self._connected_at = 0.0
        if cm is not None:
            try:
                await cm.__aexit__(None, None, None)  # type: ignore[attr-defined]
            except Exception:
                pass
        return age_s

    async def warm_connect(self) -> None:
        try:
            await self.ensure_connected()
        except Exception as exc:
            logger.warning("Warm connect failed (will retry on turn): %s", exc)

    async def close(self) -> None:
        self._stop_event.set()
        if self._duplex_task and not self._duplex_task.done():
            self._duplex_task.cancel()
            try:
                await self._duplex_task
            except (asyncio.CancelledError, Exception):
                pass
            self._duplex_task = None
        for t in list(self._tool_tasks.values()):
            t.cancel()
        self._tool_tasks.clear()

        cm = self._session_cm
        self._session_cm = None
        self._active_session = None
        if cm is not None:
            try:
                await cm.__aexit__(None, None, None)  # type: ignore[attr-defined]
            except Exception:
                pass

    def clear_quota_pause(self) -> None:
        self.quota_paused = False
        self.quota_paused_at = 0.0
        self.last_quota_error = ""

    def start_full_duplex(self, audio_queue: asyncio.Queue[bytes]) -> None:
        if self._duplex_task and not self._duplex_task.done():
            return
        if self.quota_paused and (time.monotonic() - self.quota_paused_at) < self.quota_cooldown_s:
            return
        self.quota_paused = False
        self._stop_event.clear()
        self._duplex_task = asyncio.create_task(self._duplex_supervisor(audio_queue), name="gemini-live-duplex")

    async def _duplex_supervisor(self, audio_queue: asyncio.Queue[bytes]) -> None:
        consecutive_failures = 0
        while not self._stop_event.is_set():
            try:
                session = await self.ensure_connected()
                consecutive_failures = 0
                recv_task = asyncio.create_task(self._receive_loop(session), name="live-recv")
                audio_task = asyncio.create_task(self._audio_uplink_loop(session, audio_queue), name="live-audio-up")
                video_task = asyncio.create_task(self._video_uplink_loop(session), name="live-video-up")
                done, pending = await asyncio.wait(
                    {recv_task, audio_task, video_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for p in pending:
                    p.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                for d in done:
                    exc = d.exception()
                    if exc:
                        raise exc
                # Clean exit (e.g. 1000 normal close) — stop loop cleanly.
                break
            except asyncio.CancelledError:
                break
            except Exception as exc:
                # 1. Fatal quota / billing error (1011 / 429 / RESOURCE_EXHAUSTED): STOP immediately!
                if is_quota_error(exc):
                    self.quota_paused = True
                    self.quota_paused_at = time.monotonic()
                    self.last_quota_error = str(exc)[:200]
                    await self._reset_session(exc)
                    logger.error("Gemini Live quota exhausted (stopping reconnect loop): %s", self.last_quota_error)
                    trace_event(
                        "live",
                        "quota_exhausted",
                        level="ERROR",
                        data={"code": getattr(exc, "code", None), "error": self.last_quota_error},
                    )
                    if self.on_quota_exhausted:
                        self.on_quota_exhausted(self.last_quota_error)
                    break

                # 2. Normal WebSocket close 1000: exit quietly without unawaited task warnings.
                if is_clean_close_1000(exc):
                    await self._reset_session(None)
                    trace_event("live", "closed_clean_1000", level="INFO", data={"has_resume_handle": bool(self._resume_handle)})
                    break

                # 3. Idle 1008 inactivity close: drop cleanly into Wake-Word Standby instead of looping!
                if is_inactivity_1008(exc):
                    await self._reset_session(exc)
                    logger.info("Gemini Live idle 1008 close; dropping to wake standby.")
                    trace_event("live", "idle_1008_standby", level="INFO", data={"error": str(exc)[:180]})
                    if self.on_idle_disconnect:
                        self.on_idle_disconnect()
                    break

                consecutive_failures += 1
                is_go_away = isinstance(exc, ConnectionResetError) and "GO_AWAY" in str(exc)
                if is_go_away:
                    consecutive_failures = 0
                    delay_s = 0.05
                else:
                    delay_s = self._compute_backoff_s(consecutive_failures)
                code = getattr(exc, "code", None)
                age_s = await self._reset_session(None if is_go_away else exc)
                logger.warning(
                    "Full-duplex Live loop interrupted (code=%s, err=%s, age=%.1fs); reconnecting in %.2fs (resumed=%s)",
                    code,
                    exc,
                    age_s,
                    delay_s,
                    bool(self._resume_handle),
                )
                trace_event(
                    "live",
                    "reconnect_scheduled",
                    level="WARN",
                    data={
                        "code": code,
                        "error": str(exc)[:200],
                        "age_s": round(age_s, 2),
                        "delay_s": delay_s,
                        "attempt": consecutive_failures,
                        "has_resume_handle": bool(self._resume_handle),
                    },
                )
                await asyncio.sleep(delay_s)

    async def _receive_loop(self, session: object) -> None:
        try:
            while not self._stop_event.is_set():
                async for response in session.receive():  # type: ignore[attr-defined]
                    self._process_response(session, response)
                    if getattr(response, "go_away", None) is not None:
                        logger.warning("Gemini Live GoAway received; triggering clean resumption reconnect.")
                        raise ConnectionResetError("GO_AWAY")
        except Exception as exc:
            if is_clean_close_1000(exc):
                return
            raise

    def _process_response(self, session: object, response: object) -> tuple[bool, bool]:
        had_tool = False
        had_text = False

        # Capture session resumption handle
        res_upd = getattr(response, "session_resumption_update", None)
        if res_upd is not None:
            new_handle = getattr(res_upd, "new_handle", None)
            if new_handle:
                self._resume_handle = str(new_handle)

        # Tool call cancellation
        tc_cancel = getattr(response, "tool_call_cancellation", None)
        if tc_cancel is not None:
            for cid in (getattr(tc_cancel, "ids", None) or []):
                task = self._tool_tasks.pop(str(cid), None)
                if task and not task.done():
                    task.cancel()

        # NON_BLOCKING tool calls
        tool_call = getattr(response, "tool_call", None)
        if tool_call and getattr(tool_call, "function_calls", None):
            had_tool = True
            for fc in tool_call.function_calls:
                fid = str(fc.id or "")
                task = asyncio.create_task(
                    self._execute_and_reply(session, fc),
                    name=f"tool-{fc.name}",
                )
                if fid:
                    self._tool_tasks[fid] = task
                    task.add_done_callback(lambda _, k=fid: self._tool_tasks.pop(k, None))

        server_content = getattr(response, "server_content", None)
        if server_content is not None:
            if getattr(server_content, "interrupted", False) and self.on_interrupted:
                self.on_interrupted()

            in_tx = getattr(server_content, "input_transcription", None)
            if in_tx and getattr(in_tx, "text", None) and self.on_input_text:
                self.on_input_text(in_tx.text)

            model_turn = getattr(server_content, "model_turn", None)
            parts = getattr(model_turn, "parts", None) or []
            if parts and self._last_eos_ts > 0.0 and self.last_post_eos_ttfa_ms is None:
                self.last_post_eos_ttfa_ms = (time.perf_counter() - self._last_eos_ts) * 1000.0
                logger.info("Gemini Live post_eos_ttfa_ms=%.0f", self.last_post_eos_ttfa_ms)
            if getattr(server_content, "turn_complete", False):
                if self._turn_start_ts > 0.0:
                    total_turn_ms = (time.perf_counter() - self._turn_start_ts) * 1000.0
                    speech_ms = ((self._last_eos_ts - self._speech_start_ts) * 1000.0) if (self._speech_start_ts > 0 and self._last_eos_ts >= self._speech_start_ts) else 0.0
                    trace_event(
                        "live",
                        "turn_complete",
                        elapsed_ms=total_turn_ms,
                        data={
                            "speech_ms": round(speech_ms, 1),
                            "post_eos_ttfa_ms": round(self.last_post_eos_ttfa_ms, 1) if self.last_post_eos_ttfa_ms is not None else None,
                            "tools_called": list(self._turn_tools),
                            "verified_effects": list(self._turn_verified),
                            "total_turn_ms": round(total_turn_ms, 1),
                        },
                    )
                    self._turn_start_ts = 0.0
                    self._speech_start_ts = 0.0
                    self._turn_tools.clear()
                    self._turn_verified.clear()
                if self.on_activity:
                    self.on_activity()

            if self.on_audio:
                for part in parts:
                    inline = getattr(part, "inline_data", None)
                    data = getattr(inline, "data", None) if inline else None
                    if data:
                        if self.on_activity:
                            self.on_activity()
                        self.on_audio(bytes(data))

            out_tx = getattr(server_content, "output_transcription", None)
            if out_tx and getattr(out_tx, "text", None):
                had_text = True
                self.on_text(out_tx.text)

        return had_tool, had_text

    async def _audio_uplink_loop(self, session: object, audio_queue: asyncio.Queue[bytes]) -> None:
        while not self._stop_event.is_set():
            try:
                pcm = await asyncio.wait_for(audio_queue.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            was_in_speech = self._vad_gate.in_speech
            chunks, emit_end = self._vad_gate.process(pcm)
            if not was_in_speech and self._vad_gate.in_speech:
                now = time.perf_counter()
                self._speech_start_ts = now
                self._turn_start_ts = now
                self._turn_tools.clear()
                self._turn_verified.clear()
                if self.on_activity:
                    self.on_activity()
                if self.on_speech_onset:
                    self.on_speech_onset()
            elif chunks and self.on_activity:
                self.on_activity()
            for c in chunks:
                await session.send_realtime_input(  # type: ignore[attr-defined]
                    audio=types.Blob(data=c, mime_type="audio/pcm;rate=16000")
                )
            if emit_end:
                self._last_eos_ts = time.perf_counter()
                self.last_post_eos_ttfa_ms = None
                await session.send_realtime_input(audio_stream_end=True)  # type: ignore[attr-defined]

    async def _video_uplink_loop(self, session: object) -> None:
        while not self._stop_event.is_set():
            try:
                jpeg = await asyncio.wait_for(self._video_queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            await session.send_realtime_input(  # type: ignore[attr-defined]
                video=types.Blob(data=jpeg, mime_type="image/jpeg")
            )

    async def send_audio_chunk(self, pcm_16k_bytes: bytes) -> None:
        session = self._active_session
        if session is None or not pcm_16k_bytes:
            return
        await session.send_realtime_input(  # type: ignore[attr-defined]
            audio=types.Blob(data=pcm_16k_bytes, mime_type="audio/pcm;rate=16000")
        )

    async def send_audio_stream_end(self) -> None:
        session = self._active_session
        if session is None:
            return
        self._last_eos_ts = time.perf_counter()
        self.last_post_eos_ttfa_ms = None
        await session.send_realtime_input(audio_stream_end=True)  # type: ignore[attr-defined]

    async def send_video_frame(self, jpeg_bytes: bytes) -> None:
        if not jpeg_bytes:
            return
        if self._video_queue.full():
            try:
                self._video_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        self._video_queue.put_nowait(jpeg_bytes)

    async def send_context_update(self, text: str) -> None:
        session = self._active_session
        if session is None or not text:
            return
        await session.send_client_content(  # type: ignore[attr-defined]
            turns=types.Content(role="user", parts=[types.Part.from_text(text=text)]),
            turn_complete=False,
        )

    async def probe_handshake(self) -> dict[str, str]:
        t0 = time.perf_counter()
        await self.ensure_connected()
        elapsed_ms = (time.perf_counter() - t0) * 1000
        return {
            "status": "ok",
            "model": self.config.gemini_live_model,
            "api_version": "v1beta",
            "thinking_level": "MINIMAL",
            "elapsed_ms": f"{elapsed_ms:.1f}",
        }

    async def run_turn(self, user_prompt: str, max_reconnects: int = 1) -> str:
        """Send one text turn over the persistent warm session (multi-turn NON_BLOCKING tool loop)."""
        async with self._turn_lock:
            transcript_parts: list[str] = []
            orig_on_text = self.on_text

            def _capture(s: str) -> None:
                transcript_parts.append(s)
                orig_on_text(s)

            self.on_text = _capture
            attempt = 0
            try:
                while True:
                    reconnect_requested = False
                    try:
                        session = await self.ensure_connected()
                        await session.send_client_content(  # type: ignore[attr-defined]
                            turns=types.Content(
                                role="user",
                                parts=[types.Part.from_text(text=user_prompt)],
                            ),
                            turn_complete=True,
                        )

                        for _round in range(12):
                            round_had_tool = False
                            round_had_text = False
                            async for response in session.receive():  # type: ignore[attr-defined]
                                if getattr(response, "go_away", None) is not None:
                                    reconnect_requested = True
                                    break
                                ht, hx = self._process_response(session, response)
                                round_had_tool = round_had_tool or ht
                                round_had_text = round_had_text or hx

                            if reconnect_requested:
                                break
                            pending = list(self._tool_tasks.values())
                            if pending:
                                await asyncio.gather(*pending, return_exceptions=True)
                            if round_had_tool:
                                continue
                            if round_had_text or not round_had_tool:
                                break
                    except Exception as exc:
                        age_s = await self._reset_session(exc)
                        trace_event(
                            "live",
                            "turn_error",
                            level="WARN",
                            data={"error": str(exc)[:200], "age_s": round(age_s, 2), "attempt": attempt + 1},
                        )
                        if attempt < max_reconnects:
                            attempt += 1
                            delay_s = self._compute_backoff_s(attempt)
                            logger.warning(
                                "Gemini Live turn dropped (%s); reconnecting (%d/%d) in %.2fs...",
                                exc, attempt, max_reconnects, delay_s,
                            )
                            await asyncio.sleep(delay_s)
                            continue
                        raise

                    if reconnect_requested and attempt < max_reconnects:
                        attempt += 1
                        await self._reset_session(None)
                        continue
                    break
            finally:
                self.on_text = orig_on_text

            return "".join(transcript_parts).strip()

    async def _execute_and_reply(self, session: object, fc: types.FunctionCall) -> None:
        t0 = time.perf_counter()
        if self.on_activity:
            self.on_activity()
        tool_name = fc.name or ""
        args = dict(fc.args) if fc.args else {}
        result = await self.tool_executor.execute(tool_name, args)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        self.on_tool(tool_name, result, elapsed_ms)

        self._turn_tools.append(tool_name)
        inner = result.get("result")
        ve = inner.get("verified_effect") if isinstance(inner, dict) else None
        self._turn_verified.append(ve)

        scheduling = choose_tool_scheduling(tool_name, result)
        trace_event(
            "live",
            "tool_reply",
            elapsed_ms=elapsed_ms,
            data={"tool": tool_name, "ok": result.get("ok"), "verified_effect": ve, "scheduling": scheduling},
        )
        if self.on_activity:
            self.on_activity()

        await session.send_tool_response(  # type: ignore[attr-defined]
            function_responses=[
                types.FunctionResponse(
                    id=fc.id,
                    name=fc.name,
                    response=result,
                    scheduling=scheduling,
                )
            ]
        )

from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable

from google import genai
from google.genai import types

from brain.tools import ToolExecutor, build_function_declarations
from config import Config

logger = logging.getLogger(__name__)

SYSTEM_INSTRUCTION = """You are WinSkydive, a fast, autonomous Windows 11 desktop copilot.
- Chain tools autonomously without asking the user to click intermediate icons or confirm simple navigation.
- For browser goals like "open Gemini in a new tab and ask it X":
  1. Call browser_open_tab(url="https://gemini.google.com/app", wait_for_load=true)
  2. Call browser_wait_ready(tab_id=...)
  3. Call browser_dom_snapshot(tab_id=...)
  4. Find the prompt textbox ref and call browser_act(tab_id=..., ref=..., action="type", text="X", enter=true)
  5. Confirm the action result concisely in 1-2 short sentences.
- For desktop apps (e.g., WhatsApp, VS Code, Chrome, Notepad), call app_launch_or_focus.
- Never guess screen coordinates. If a tool returns an error, report it clearly and suggest the fix."""


def build_live_client(config: Config) -> genai.Client:
    """Create a GenAI client pinned strictly to api_version='v1beta' (required for Live API)."""
    if not config.gemini_api_key:
        raise ValueError("GEMINI_API_KEY is missing. Copy .env.example to .env and add your key.")
    return genai.Client(
        api_key=config.gemini_api_key,
        http_options={"api_version": "v1beta"},
    )


def build_live_config(mcp_bridge: object | None = None) -> types.LiveConnectConfig:
    """Build LiveConnectConfig enforcing uppercase MINIMAL thinking and NON_BLOCKING tools."""
    return types.LiveConnectConfig(
        response_modalities=[types.Modality.AUDIO],
        output_audio_transcription=types.AudioTranscriptionConfig(),
        thinking_config=types.ThinkingConfig(thinking_level="MINIMAL"),
        system_instruction=types.Content(
            parts=[types.Part.from_text(text=SYSTEM_INSTRUCTION)]
        ),
        tools=[types.Tool(function_declarations=build_function_declarations(mcp_bridge))],
    )


class LiveSessionManager:
    """Gear 1 gemini-live-1 WebSocket session with non-blocking tool dispatch & GoAway reconnect."""

    def __init__(
        self,
        config: Config,
        tool_executor: ToolExecutor,
        on_text: Callable[[str], None] | None = None,
        on_tool: Callable[[str, dict, float], None] | None = None,
        on_audio: Callable[[bytes], None] | None = None,
        on_interrupted: Callable[[], None] | None = None,
    ) -> None:
        self.config = config
        self.tool_executor = tool_executor
        self.on_text = on_text or (lambda s: print(s, end="", flush=True))
        self.on_tool = on_tool or (lambda name, res, ms: None)
        self.on_audio = on_audio
        self.on_interrupted = on_interrupted
        self._client: genai.Client | None = None
        self._active_session: object | None = None

    @property
    def is_live_active(self) -> bool:
        return self._active_session is not None

    async def send_audio_chunk(self, pcm_16k_bytes: bytes) -> None:
        session = self._active_session
        if session is None or not pcm_16k_bytes:
            return
        await session.send_realtime_input(  # type: ignore[attr-defined]
            audio=types.Blob(data=pcm_16k_bytes, mime_type="audio/pcm;rate=16000")
        )

    async def send_video_frame(self, jpeg_bytes: bytes) -> None:
        session = self._active_session
        if session is None or not jpeg_bytes:
            return
        await session.send_realtime_input(  # type: ignore[attr-defined]
            video=types.Blob(data=jpeg_bytes, mime_type="image/jpeg")
        )

    async def send_context_update(self, text: str) -> None:
        session = self._active_session
        if session is None or not text:
            return
        await session.send_client_content(  # type: ignore[attr-defined]
            turns=types.Content(role="user", parts=[types.Part.from_text(text=text)]),
            turn_complete=False,
        )

    async def probe_handshake(self) -> dict[str, str]:
        """Quick connection handshake check against gemini-live-1 (v1beta, MINIMAL)."""
        client = build_live_client(self.config)
        live_cfg = build_live_config(getattr(self.tool_executor, "mcp_bridge", None))
        t0 = time.perf_counter()
        async with asyncio.timeout(self.config.live_connect_timeout_s):
            async with client.aio.live.connect(model=self.config.gemini_live_model, config=live_cfg):
                elapsed_ms = (time.perf_counter() - t0) * 1000
                return {
                    "status": "ok",
                    "model": self.config.gemini_live_model,
                    "api_version": "v1beta",
                    "thinking_level": "MINIMAL",
                    "elapsed_ms": f"{elapsed_ms:.1f}",
                }

    async def run_turn(self, user_prompt: str, max_reconnects: int = 1) -> str:
        """Send one user goal to gemini-live-1, execute chained NON_BLOCKING tools, return transcript."""
        if self._client is None:
            self._client = build_live_client(self.config)
        live_cfg = build_live_config(getattr(self.tool_executor, "mcp_bridge", None))

        transcript_parts: list[str] = []
        attempt = 0

        while True:
            reconnect_requested = False
            pending_tasks: set[asyncio.Task[None]] = set()
            awaiting_followup = False
            saw_followup_content = False

            try:
                async with self._client.aio.live.connect(
                    model=self.config.gemini_live_model,
                    config=live_cfg,
                ) as session:
                    self._active_session = session
                    await session.send_client_content(
                        turns=types.Content(
                            role="user",
                            parts=[types.Part.from_text(text=user_prompt)],
                        ),
                        turn_complete=True,
                    )

                    # In google-genai, session.receive() yields events for ONE server turn and exits on turn_complete.
                    # Loop until the model completes a turn with zero pending/recent tool calls.
                    max_tool_rounds = 12
                    for _round in range(max_tool_rounds):
                        round_had_tool_call = False
                        round_had_text = False

                        async for response in session.receive():
                            # Handle GoAway cleanly with reconnect.
                            if getattr(response, "go_away", None) is not None:
                                logger.warning("Gemini Live received GoAway; scheduling reconnect.")
                                reconnect_requested = True
                                break

                            # Handle tool calls WITHOUT blocking the receive loop.
                            tool_call = getattr(response, "tool_call", None)
                            if tool_call and getattr(tool_call, "function_calls", None):
                                round_had_tool_call = True
                                for fc in tool_call.function_calls:
                                    task = asyncio.create_task(
                                        self._execute_and_reply(session, fc),
                                        name=f"tool-{fc.name}",
                                    )
                                    pending_tasks.add(task)
                                    task.add_done_callback(pending_tasks.discard)

                            # Route audio PCM (if Live Audio callback set) & handle barge-in interrupted.
                            server_content = getattr(response, "server_content", None)
                            if server_content is not None:
                                if getattr(server_content, "interrupted", False) and self.on_interrupted:
                                    self.on_interrupted()

                                model_turn = getattr(server_content, "model_turn", None)
                                parts = getattr(model_turn, "parts", None) or []
                                if self.on_audio:
                                    for part in parts:
                                        inline = getattr(part, "inline_data", None)
                                        data = getattr(inline, "data", None) if inline else None
                                        if data:
                                            self.on_audio(bytes(data))

                                out_tx = getattr(server_content, "output_transcription", None)
                                if out_tx and getattr(out_tx, "text", None):
                                    round_had_text = True
                                    text = out_tx.text
                                    transcript_parts.append(text)
                                    self.on_text(text)

                        if reconnect_requested:
                            break

                        if pending_tasks:
                            await asyncio.gather(*pending_tasks, return_exceptions=True)

                        # Continue receiving the model's follow-up turn after tool execution.
                        if round_had_tool_call:
                            continue

                        # If we got neither a tool call nor final text, stop cleanly.
                        if round_had_text or not round_had_tool_call:
                            break

            except Exception:
                for t in pending_tasks:
                    t.cancel()
                raise
            finally:
                self._active_session = None

            if reconnect_requested and attempt < max_reconnects:
                attempt += 1
                logger.info("Reconnecting Gemini Live session (attempt %d/%d)...", attempt, max_reconnects)
                continue
            break

        return "".join(transcript_parts).strip()

    async def _execute_and_reply(self, session: object, fc: types.FunctionCall) -> None:
        t0 = time.perf_counter()
        args = dict(fc.args) if fc.args else {}
        result = await self.tool_executor.execute(fc.name or "", args)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        self.on_tool(fc.name or "", result, elapsed_ms)

        await session.send_tool_response(  # type: ignore[attr-defined]
            function_responses=[
                types.FunctionResponse(
                    id=fc.id,
                    name=fc.name,
                    response=result,
                    scheduling="WHEN_IDLE",
                )
            ]
        )

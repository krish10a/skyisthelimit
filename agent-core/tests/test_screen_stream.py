from unittest.mock import AsyncMock, MagicMock

from config import Config
from daemon import AgentHub


async def test_screen_frame_drops_redacted_and_forwards_valid() -> None:
    hub = AgentHub(Config())
    hub.live = MagicMock()
    hub.live.is_live_active = True
    hub.live.send_video_frame = AsyncMock()

    # Redacted frame MUST be dropped (never sent to Gemini Live)
    hub.handle_screen_frame({"redacted": True, "process": "Bitwarden", "jpeg_b64": "ZmFrZQ=="})
    hub.live.send_video_frame.assert_not_awaited()

    # Valid frame forwarded cleanly
    hub.handle_screen_frame({"redacted": False, "process": "Notepad", "jpeg_b64": "ZmFrZQ=="})
    # Allow scheduled task to run
    import asyncio
    await asyncio.sleep(0.05)
    hub.live.send_video_frame.assert_awaited_once_with(b"fake")


def test_settings_changed_updates_hub_and_echo_gate() -> None:
    hub = AgentHub(Config(voice_mode_default="local"))
    assert hub.voice_mode == "local"
    assert hub.echo_gate is True
    assert hub.show_reticles is True

    hub.apply_settings({"voice_mode": "live", "show_reticles": False, "echo_gate": False})
    assert hub.voice_mode == "live"
    assert hub.show_reticles is False
    assert hub.echo_gate is False
    assert hub.audio.echo_gate is False

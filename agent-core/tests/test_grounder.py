from unittest.mock import AsyncMock, patch

from brain.grounder import (
    GroundingResult,
    VisionGrounder,
    parse_grounding_payload,
    project_norm_to_physical,
)
from config import Config


def test_parse_strict_point_json() -> None:
    rect = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    res = parse_grounding_payload(
        '{"found": true, "x": 500, "y": 250, "confidence": 0.92, "label": "Send"}',
        rect,
        provider="test",
    )
    assert res.found is True
    assert res.x == 500 and res.y == 250
    assert res.phys_x == 960 and res.phys_y == 270
    assert res.label == "Send"


def test_parse_bbox_to_center_and_negative_monitor_offset() -> None:
    # Secondary monitor positioned left of primary at (-1920, 0), 125%/150% scaled physical size
    rect = {"left": -1920, "top": 120, "width": 1920, "height": 1080}
    res = parse_grounding_payload(
        '{"found": true, "bbox": [200, 400, 400, 600], "label": "OK"}',
        rect,
        provider="test",
    )
    assert res.found is True
    assert res.x == 300 and res.y == 500
    assert res.phys_x == -1920 + int(round(0.3 * 1920))
    assert res.phys_y == 120 + int(round(0.5 * 1080))


def test_parse_clamps_out_of_range_coords() -> None:
    rect = {"left": 0, "top": 0, "width": 1000, "height": 1000}
    res = parse_grounding_payload('{"found": true, "x": 1400, "y": -50}', rect, provider="test")
    assert res.found is True
    assert res.x == 1000 and res.y == 0
    assert res.phys_x == 1000 and res.phys_y == 0


def test_project_norm_to_physical_scaled_rect() -> None:
    rect = {"left": 100, "top": 200, "width": 2400, "height": 1500}
    px, py = project_norm_to_physical(250, 500, rect)
    assert (px, py) == (700, 950)


async def test_redacted_screen_blocks_grounding() -> None:
    cfg = Config(nvidia_api_key="nvapi-test", gemini_api_key="gm-test")
    g = VisionGrounder(cfg)
    res = await g.locate_element("Password field", "abc", {"left": 0, "top": 0, "width": 100, "height": 100}, redacted=True)
    assert res.found is False
    assert res.reason == "BLOCKED_PRIVACY_WINDOW"


async def test_nvidia_error_falls_back_to_gemini() -> None:
    cfg = Config(grounder_provider="nvidia", nvidia_api_key="nvapi-test", gemini_api_key="gm-test")
    g = VisionGrounder(cfg)
    fake_gemini = GroundingResult(found=True, x=500, y=500, phys_x=500, phys_y=500, provider="gemini:gemini-3.8-flash")
    with (
        patch.object(g, "_locate_nvidia", new=AsyncMock(side_effect=RuntimeError("NV 500"))),
        patch.object(g, "_locate_gemini", new=AsyncMock(return_value=fake_gemini)) as m_gem,
    ):
        res = await g.locate_element("Send button", "ZmFrZQ==", {"left": 0, "top": 0, "width": 1000, "height": 1000})
    assert res.found is True
    assert res.provider.startswith("gemini:")
    m_gem.assert_awaited_once()

from brain.router import LocalRouter
from config import Config


def make_router() -> LocalRouter:
    return LocalRouter(Config())


def test_gear0_open_whatsapp() -> None:
    r = make_router().route("open WhatsApp")
    assert r is not None
    assert r.tool == "app_launch_or_focus"
    assert r.args == {"query": "WhatsApp"}


def test_gear0_polite_prefixes_and_aliases() -> None:
    r = make_router().route("Hey WinSkydive, could you please launch VS Code?")
    assert r is not None
    assert r.tool == "app_launch_or_focus"
    assert r.args == {"query": "VS Code"}


def test_gear0_switch_to_app() -> None:
    r = make_router().route("switch to Chrome")
    assert r is not None
    assert r.tool == "app_launch_or_focus"
    assert r.args == {"query": "Chrome"}


def test_gear0_open_gemini_shortcut_only() -> None:
    r = make_router().route("open Gemini")
    assert r is not None
    assert r.tool == "browser_open_tab"
    assert r.args["url"] == "https://gemini.google.com/app"


def test_gear0_open_gemini_new_tab_only() -> None:
    r = make_router().route("open gemini in a new tab")
    assert r is not None
    assert r.tool == "browser_open_tab"
    assert r.args["url"] == "https://gemini.google.com/app"


def test_gear0_list_windows_and_tabs() -> None:
    router = make_router()
    assert router.route("list windows").tool == "window_list"  # type: ignore[union-attr]
    assert router.route("show tabs").tool == "browser_list_tabs"  # type: ignore[union-attr]


def test_gear1_fallthrough_compound_gemini_prompt() -> None:
    r = make_router().route("open Gemini in a new tab and ask it to explain WSJF in 2 lines")
    assert r is None


def test_gear1_fallthrough_whatsapp_send() -> None:
    r = make_router().route("open WhatsApp and tell Raj I am running late")
    assert r is None

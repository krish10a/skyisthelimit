from config import Config
from safety.guardrails import ActionTier, Guardrails


def make_guardrails() -> Guardrails:
    return Guardrails(Config())


def test_tier1_auto_allow_app_and_nav() -> None:
    g = make_guardrails()
    assert g.classify("app_launch_or_focus", {"query": "WhatsApp"}).tier == ActionTier.TIER_1_ALLOW
    assert g.classify("window_list", {}).tier == ActionTier.TIER_1_ALLOW
    assert g.classify("browser_open_tab", {"url": "https://gemini.google.com/app"}).tier == ActionTier.TIER_1_ALLOW
    assert g.classify("browser_dom_snapshot", {}, current_url="https://gemini.google.com/app").tier == ActionTier.TIER_1_ALLOW


def test_tier1_ai_assistant_safelist_prompt_submit() -> None:
    g = make_guardrails()
    d = g.classify(
        "browser_act",
        {"action": "type", "text": "Explain WSJF in 2 lines", "enter": True},
        current_url="https://gemini.google.com/app",
    )
    assert d.tier == ActionTier.TIER_1_ALLOW
    assert d.reason == "AI_SAFELIST"


def test_tier2_confirm_whatsapp_and_gmail_send() -> None:
    g = make_guardrails()
    d_wa = g.classify(
        "browser_act",
        {"action": "type", "text": "Hello", "enter": True},
        current_url="https://web.whatsapp.com/",
    )
    assert d_wa.tier == ActionTier.TIER_2_CONFIRM

    d_gmail = g.classify(
        "browser_act",
        {"action": "click", "ref": 12},
        current_url="https://mail.google.com/mail/u/0/#inbox",
        target_label="Send",
    )
    assert d_gmail.tier == ActionTier.TIER_2_CONFIRM


def test_tier2_confirm_destructive_button() -> None:
    g = make_guardrails()
    d = g.classify(
        "browser_act",
        {"action": "click", "ref": 5},
        current_url="https://example.com/settings",
        target_label="Delete account",
    )
    assert d.tier == ActionTier.TIER_2_CONFIRM


def test_tier3_block_password_manager_and_banking() -> None:
    g = make_guardrails()
    for url in (
        "https://vault.bitwarden.com/#/vault",
        "https://my.1password.com/app",
        "https://www.hdfcbank.com/personal/pay",
        "chrome://settings",
        "edge://flags",
    ):
        d = g.classify("browser_dom_snapshot", {}, current_url=url)
        assert d.tier == ActionTier.TIER_3_BLOCK, f"Expected block for {url}"
        assert d.reason == "BLOCKED_PRIVACY_DOMAIN"


def test_tier3_block_password_manager_process() -> None:
    g = make_guardrails()
    d = g.classify("app_launch_or_focus", {"query": "Bitwarden"})
    assert d.tier == ActionTier.TIER_3_BLOCK

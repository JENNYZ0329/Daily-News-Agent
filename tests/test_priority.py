from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from src.priority import assess_priority, detect_core_signals, get_source_tier, noise_penalty


def make_item(title: str, summary: str, source: str = "Reuters", url: str = "https://reuters.com/x"):
    return SimpleNamespace(
        title=title,
        summary=summary,
        source=source,
        url=url,
        entities=[],
        published_utc=datetime.now(timezone.utc) - timedelta(hours=2),
    )


def test_rba_rate_inflation_is_top_and_must_include():
    item = make_item(
        "RBA flags higher-for-longer interest rate path as inflation remains sticky",
        "RBA statement highlights inflation persistence and policy response considerations.",
        source="RBA Media releases",
        url="https://www.rba.gov.au/media",
    )
    out = assess_priority(item)
    assert out.domain_relevant is True
    assert out.must_include is True
    assert out.priority_tier in (0, 1)


def test_bank_earnings_get_tier_1():
    item = make_item(
        "ANZ earnings rise as NIM stabilises and impairment charges moderate",
        "Bank results showed profit resilience and credit-quality trends.",
        source="Reuters",
    )
    out = assess_priority(item)
    assert out.domain_relevant is True
    assert out.priority_tier == 1


def test_politics_story_gets_dropped():
    item = make_item(
        "Minister faces parliament hearing over campaign donations",
        "Political scandal dominates media coverage in election cycle.",
        source="General News",
        url="https://example.com/politics",
    )
    out = assess_priority(item)
    assert out.domain_relevant is False
    assert out.priority_tier == 4


def test_crime_story_gets_dropped():
    item = make_item(
        "Police arrest suspect in missing person murder investigation",
        "Court hearing expected after police operation.",
        source="BBC",
        url="https://bbc.com/news/crime",
    )
    out = assess_priority(item)
    assert out.domain_relevant is False
    assert out.priority_tier == 4


def test_aml_sanctions_exception_kept_despite_crime_terms():
    item = make_item(
        "Police and regulators probe sanctions and AML failures at lender",
        "Investigation focuses on anti-money laundering controls and sanctions screening.",
        source="Reuters",
    )
    out = assess_priority(item)
    assert out.domain_relevant is True
    assert out.priority_tier <= 2
    assert any("FIN_REG" == code for code in out.reason_codes)


def test_thin_snippet_adds_penalty():
    p = noise_penalty("rba rate inflation", "short")
    assert p["thin_snippet"] > 0


def test_source_tier_official_domain_is_0():
    assert get_source_tier("Some Source", "https://www.rba.gov.au/rss") == 0


def test_source_tier_reuters_is_1():
    assert get_source_tier("Reuters", "https://www.reuters.com/world") == 1


def test_source_tier_other_is_2():
    assert get_source_tier("Random Blog", "https://random.example.com/post") == 2


def test_detect_core_signals_infra_ai():
    signals = detect_core_signals("Hyperscale data center capex and power demand drive semiconductor orders")
    assert "INFRA_AI" in signals


def test_capital_markets_signal_prioritised_over_noise():
    item = make_item(
        "Major bank launches bond issuance despite political noise",
        "Bond issuance and fundraising plans indicate capital market activity.",
        source="Financial Times",
        url="https://ft.com/content/abc",
    )
    out = assess_priority(item)
    assert out.domain_relevant is True
    assert out.priority_tier <= 2
    assert "CAPITAL_MARKETS" in out.reason_codes

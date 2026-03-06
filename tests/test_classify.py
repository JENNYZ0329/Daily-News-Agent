from __future__ import annotations

from types import SimpleNamespace

from src.classify import (
    LLMResult,
    classify_with_llm,
    domain_gate,
    infer_categories_from_rules,
    validate_category_consistency,
)


def make_item(title: str, summary: str = "", source: str = "Test Source", url: str = "https://example.com"):
    return SimpleNamespace(title=title, summary=summary, source=source, url=url)


class _FakeResponse:
    def __init__(self, output_text: str):
        self.output_text = output_text


class _FakeResponses:
    def __init__(self, output_text: str):
        self._output_text = output_text

    def create(self, **kwargs):
        return _FakeResponse(self._output_text)


class _FakeClient:
    def __init__(self, output_text: str):
        self.responses = _FakeResponses(output_text)


def test_domain_gate_rejects_crime_missing_news():
    item = make_item("Police search for missing teenager after suspected murder", "Court hearing next week")
    result = domain_gate(item)
    assert result.passed is False
    assert result.reject_reason == "social_or_crime_news_without_finance_relevance"


def test_domain_gate_passes_financial_regulation_news():
    item = make_item("ASIC issues new lending disclosure rule", "Bank compliance deadlines updated")
    result = domain_gate(item)
    assert result.passed is True
    assert result.gate == "hard_pass"


def test_domain_gate_soft_for_ambiguous_story():
    item = make_item("Prime minister discusses cabinet changes", "No financial policy details")
    result = domain_gate(item)
    assert result.passed is True
    assert result.gate == "soft"


def test_domain_gate_keeps_financial_crime_exception():
    item = make_item("Police investigate money laundering network", "AML failures at several firms")
    result = domain_gate(item)
    assert result.passed is True


def test_validate_keeps_regulation_with_evidence():
    item = make_item("APRA updates prudential standard", "New compliance and AML requirements")
    llm = LLMResult(
        relevant=True,
        categories=["Regulation"],
        confidence=0.92,
        evidence_matched_phrases=["APRA", "prudential standard"],
        evidence_reason="Direct regulatory action.",
        reject_reason=None,
    )
    out = validate_category_consistency(item, llm)
    assert out.final_relevant is True
    assert out.final_categories == ["Regulation"]


def test_validate_drops_regulation_without_evidence():
    item = make_item("Political debate intensifies", "Parliament clash over unrelated issue")
    llm = LLMResult(
        relevant=True,
        categories=["Regulation"],
        confidence=0.71,
        evidence_matched_phrases=["parliament"],
        evidence_reason="Government news",
        reject_reason=None,
    )
    out = validate_category_consistency(item, llm)
    assert out.final_relevant is False
    assert out.final_categories == []
    assert out.dropped_categories[0]["category"] == "Regulation"


def test_validate_keeps_data_centers_ai_with_evidence():
    item = make_item("Hyperscale data center capex rises", "Cloud compute demand and power grid upgrades accelerate")
    llm = LLMResult(
        relevant=True,
        categories=["Data Centers/AI"],
        confidence=0.88,
        evidence_matched_phrases=["data center", "cloud compute", "power grid"],
        evidence_reason="Direct AI infrastructure signal.",
        reject_reason=None,
    )
    out = validate_category_consistency(item, llm)
    assert out.final_relevant is True
    assert out.final_categories == ["Data Centers/AI"]


def test_validate_drops_data_centers_ai_without_evidence():
    item = make_item("Celebrity event draws large crowd", "Entertainment update")
    llm = LLMResult(
        relevant=True,
        categories=["Data Centers/AI"],
        confidence=0.62,
        evidence_matched_phrases=["large crowd"],
        evidence_reason="Weak",
        reject_reason=None,
    )
    out = validate_category_consistency(item, llm)
    assert out.final_relevant is False
    assert out.final_categories == []
    assert out.dropped_categories[0]["category"] == "Data Centers/AI"


def test_infer_categories_picks_datacenter_variants():
    item = make_item(
        "New datacenter campus financing announced",
        "Colocation operators raise capex for AI infrastructure and substation upgrades",
    )
    inferred = infer_categories_from_rules(item)
    assert "Data Centers/AI" in inferred


def test_validate_keeps_data_centers_ai_with_datacenter_spelling():
    item = make_item(
        "Datacenter expansion drives utility transmission upgrades",
        "AI infrastructure demand lifts colocation capex plans",
    )
    llm = LLMResult(
        relevant=True,
        categories=["Data Centers/AI"],
        confidence=0.86,
        evidence_matched_phrases=["datacenter", "colocation", "transmission"],
        evidence_reason="Direct AI infra and power backbone signal.",
        reject_reason=None,
    )
    out = validate_category_consistency(item, llm)
    assert out.final_relevant is True
    assert out.final_categories == ["Data Centers/AI"]


def test_classify_with_llm_filters_unknown_categories():
    payload = (
        '{"relevant": true, "categories": ["Regulation", "Sports"], "confidence": 0.85, '
        '"evidence": {"matched_phrases": ["ASIC", "loan disclosure"], "reason": "ASIC rule update"}, '
        '"reject_reason": ""}'
    )
    client = _FakeClient(payload)
    item = make_item("ASIC 发布贷款披露新规", "监管要求银行更新披露格式")
    out = classify_with_llm(client, item)
    assert out.relevant is True
    assert out.categories == ["Regulation"]
    assert out.confidence == 0.85

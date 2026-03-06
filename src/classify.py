from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List

ALLOWED_CATEGORIES = [
    "Macro/Rates",
    "Regulation",
    "Banking/Credit",
    "Markets",
    "FX",
    "Commodities/Energy",
    "Data Centers/AI",
    "China",
    "Australia",
    "Geopolitics/Risk",
]

CATEGORY_TO_SECTION = {
    "Macro/Rates": "Macro / Rates",
    "Regulation": "Regulation",
    "Banking/Credit": "Banking / Credit",
    "Markets": "Markets (Equities/FX/Commodities)",
    "FX": "Markets (Equities/FX/Commodities)",
    "Commodities/Energy": "Markets (Equities/FX/Commodities)",
    "Data Centers/AI": "Data Centers / AI / Digital Infrastructure",
    "China": "China Watch",
    "Australia": "Macro / Rates",
    "Geopolitics/Risk": "Risk Watch (geopolitics/shipping/energy volatility)",
}

FINANCE_PASS_TERMS = [
    "rba", "reserve bank of australia", "asic", "apra", "fed", "federal reserve", "ecb",
    "treasury", "sec", "fincen", "basel", "aml", "anti-money laundering", "sanction",
    "rate", "interest rate", "inflation", "bond", "credit", "loan", "lending", "capital",
    "liquidity", "ipo", "m&a", "merger", "acquisition", "private equity", "data center", "data centre",
    "datacenter", "data-centre", "data-center", "digital center", "digital centre", "colocation", "co-location",
    "hyperscale", "grid", "power demand", "substation", "transmission", "fx", "currency", "yield",
    "infrastructure debt", "project finance", "infrastructure financing", "loaning",
    "监管", "利率", "通胀",
    "债券", "信贷", "贷款", "资本", "流动性", "制裁", "反洗钱", "并购", "首次公开募股",
    "数据中心", "智算中心", "算力中心", "机房", "电网", "电力需求", "算力", "芯片", "云计算", "液冷", "变电站", "输电", "金融监管",
]

EXCLUDE_TERMS = [
    "murder", "killed", "missing", "arrested", "suspect", "police", "trial", "court", "cartel",
    "drone attack", "kidnapped", "homicide", "assault", "rape", "shooting", "stabbing", "尸体",
    "凶杀", "谋杀", "失踪", "被捕", "嫌疑人", "警方", "审判", "法院", "贩毒集团", "无人机袭击",
    "绑架", "枪击", "刺伤", "娱乐八卦", "明星绯闻",
]

REGULATION_EVIDENCE_TERMS = [
    "asic", "apra", "rba", "sec", "fincen", "basel", "aml", "anti-money laundering",
    "sanction", "prudential", "supervis", "compliance", "监管", "反洗钱", "制裁", "合规",
    "央行", "证监", "银保监",
]

DC_AI_EVIDENCE_TERMS = [
    "ai", "artificial intelligence", "cloud", "data center", "data centre", "digital center", "digital centre",
    "datacenter", "data-center", "data-centre", "colocation", "co-location", "server campus", "server farm",
    "compute", "gpu", "chip", "semiconductor", "power grid", "power demand", "substation", "transmission", "capex",
    "digital infrastructure", "ai infrastructure", "inference", "training cluster", "hyperscale", "nvidia", "h100", "h200", "gb200",
    "数据中心", "智算中心", "算力中心", "机房", "人工智能", "云", "算力", "芯片", "半导体", "电网", "电力", "资本开支", "数字基础设施", "液冷", "变电站", "输电",
]

FIN_CRIME_EXCEPTION_TERMS = [
    "money laundering", "aml", "fraud", "scam", "market manipulation", "insider trading",
    "反洗钱", "诈骗", "市场操纵", "内幕交易", "金融犯罪",
]


@dataclass
class GateResult:
    passed: bool
    gate: str
    reject_reason: str | None
    signals: Dict[str, List[str]] = field(default_factory=dict)


@dataclass
class LLMResult:
    relevant: bool
    categories: List[str]
    confidence: float
    evidence_matched_phrases: List[str]
    evidence_reason: str
    reject_reason: str | None


@dataclass
class ValidatedResult:
    final_relevant: bool
    final_categories: List[str]
    dropped_categories: List[Dict[str, str]]
    category_validation_notes: str


def _normalize_text(item: Any) -> str:
    title = str(getattr(item, "title", "") or "")
    summary = str(getattr(item, "summary", "") or "")
    source = str(getattr(item, "source", "") or "")
    url = str(getattr(item, "url", "") or "")
    return f"{title}\n{summary}\n{source}\n{url}".lower()


def _hits(text: str, terms: List[str]) -> List[str]:
    out: List[str] = []
    for t in terms:
        if t in text:
            out.append(t)
    return out


def map_to_section(categories: List[str]) -> str:
    for category in categories:
        if category in CATEGORY_TO_SECTION:
            return CATEGORY_TO_SECTION[category]
    return "Markets (Equities/FX/Commodities)"


def domain_gate(item: Any) -> GateResult:
    text = _normalize_text(item)
    finance_hits = _hits(text, FINANCE_PASS_TERMS)
    exclude_hits = _hits(text, EXCLUDE_TERMS)
    fin_crime_hits = _hits(text, FIN_CRIME_EXCEPTION_TERMS)

    # Strong reject: social/crime style signal and no finance relevance.
    if exclude_hits and not finance_hits and not fin_crime_hits:
        return GateResult(
            passed=False,
            gate="hard_reject",
            reject_reason="social_or_crime_news_without_finance_relevance",
            signals={"finance_hits": finance_hits, "exclude_hits": exclude_hits},
        )

    # Strong pass: direct finance/market/regulatory relevance.
    if finance_hits:
        return GateResult(
            passed=True,
            gate="hard_pass",
            reject_reason=None,
            signals={"finance_hits": finance_hits, "exclude_hits": exclude_hits},
        )

    # Soft gate: uncertain, defer to LLM classification.
    return GateResult(
        passed=True,
        gate="soft",
        reject_reason=None,
        signals={"finance_hits": finance_hits, "exclude_hits": exclude_hits},
    )


def _extract_json_blob(text: str) -> str:
    text = text.strip()
    if text.startswith("{") and text.endswith("}"):
        return text
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        return text[start : end + 1]
    return "{}"


def _clean_categories(categories: Any) -> List[str]:
    if not isinstance(categories, list):
        return []
    out: List[str] = []
    for c in categories:
        c_str = str(c).strip()
        if c_str in ALLOWED_CATEGORIES and c_str not in out:
            out.append(c_str)
    return out


def classify_with_llm(client: Any, item: Any) -> LLMResult:
    title = str(getattr(item, "title", "") or "")
    snippet = str(getattr(item, "summary", "") or "")
    source = str(getattr(item, "source", "") or "")
    prompt = (
        "You are a financial-news relevance classifier for internal bank intelligence.\n"
        "Return strict JSON only. No markdown.\n"
        "Schema:\n"
        "{\n"
        '  "relevant": true/false,\n'
        '  "categories": ["Macro/Rates", "Regulation", "Banking/Credit", "Markets", "FX", "Commodities/Energy", "Data Centers/AI", "China", "Australia", "Geopolitics/Risk"],\n'
        '  "confidence": 0.0-1.0,\n'
        '  "evidence": {"matched_phrases": ["up to 6 short copied phrases"], "reason": "one sentence"},\n'
        '  "reject_reason": "if relevant=false"\n'
        "}\n"
        "Constraints:\n"
        "- Regulation only for financial/banking/market regulation (ASIC/APRA/RBA/SEC/FinCEN/Basel/AML/sanctions).\n"
        "- Data Centers/AI only for AI/cloud/data center/datacenter/colocation/power expansion/chips/capex/digital infrastructure financing.\n"
        "- If evidence does not support a category, do not include it.\n"
        "- Social/crime/missing/entertainment stories must be relevant=false unless directly tied to financial crime, AML, sanctions, fraud, or market manipulation.\n"
        "- matched_phrases must be copied from title/snippet, short and literal.\n"
        f"Input title: {title}\n"
        f"Input snippet: {snippet}\n"
        f"Input source: {source}\n"
    )

    try:
        timeout = int(os.getenv("LLM_CLASSIFY_TIMEOUT_SEC", "15"))
        response = client.responses.create(model="gpt-4.1-mini", input=prompt, timeout=timeout)
        raw = _extract_json_blob(response.output_text)
        data = json.loads(raw)
    except Exception:
        return LLMResult(
            relevant=False,
            categories=[],
            confidence=0.0,
            evidence_matched_phrases=[],
            evidence_reason="classification_error",
            reject_reason="llm_classification_error",
        )

    relevant = bool(data.get("relevant", False))
    categories = _clean_categories(data.get("categories", []))
    confidence_raw = data.get("confidence", 0.0)
    try:
        confidence = float(confidence_raw)
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))

    evidence = data.get("evidence", {}) if isinstance(data.get("evidence", {}), dict) else {}
    phrases = evidence.get("matched_phrases", [])
    if not isinstance(phrases, list):
        phrases = []
    evidence_phrases = [str(p).strip() for p in phrases if str(p).strip()][:6]
    evidence_reason = str(evidence.get("reason", "")).strip() or "no_reason"
    reject_reason = str(data.get("reject_reason", "")).strip() or None

    if not relevant:
        categories = []

    return LLMResult(
        relevant=relevant,
        categories=categories,
        confidence=confidence,
        evidence_matched_phrases=evidence_phrases,
        evidence_reason=evidence_reason,
        reject_reason=reject_reason,
    )


def infer_categories_from_rules(item: Any) -> List[str]:
    text = _normalize_text(item)
    categories: List[str] = []

    def add(name: str) -> None:
        if name not in categories:
            categories.append(name)

    if _hits(text, ["rba", "fed", "ecb", "rate", "inflation", "cpi", "ppi", "gdp", "利率", "通胀"]):
        add("Macro/Rates")
    if _hits(text, REGULATION_EVIDENCE_TERMS):
        add("Regulation")
    if _hits(text, ["bank", "credit", "loan", "lending", "capital", "liquidity", "银行", "信贷", "贷款", "资本", "流动性"]):
        add("Banking/Credit")
    if _hits(text, ["stocks", "equities", "market", "bond", "yield", "市场", "股票", "债券", "收益率"]):
        add("Markets")
    if _hits(text, ["fx", "currency", "yuan", "renminbi", "外汇", "汇率", "人民币"]):
        add("FX")
    if _hits(text, ["oil", "gas", "lng", "commodity", "commodities", "energy", "原油", "天然气", "能源", "大宗商品"]):
        add("Commodities/Energy")
    if _hits(text, DC_AI_EVIDENCE_TERMS):
        add("Data Centers/AI")
    if _hits(text, ["china", "beijing", "shanghai", "中国", "北京", "上海"]):
        add("China")
    if _hits(text, ["australia", "australian", "canberra", "悉尼", "澳大利亚", "澳洲"]):
        add("Australia")
    if _hits(text, ["war", "conflict", "sanction", "shipping", "geopolitic", "冲突", "制裁", "航运", "地缘政治"]):
        add("Geopolitics/Risk")

    return categories


def validate_category_consistency(item: Any, llm_result: LLMResult) -> ValidatedResult:
    text = _normalize_text(item)
    final_categories = list(llm_result.categories)
    dropped: List[Dict[str, str]] = []

    if "Regulation" in final_categories:
        if not _hits(text, REGULATION_EVIDENCE_TERMS):
            final_categories.remove("Regulation")
            dropped.append({"category": "Regulation", "drop_reason": "missing_financial_regulatory_evidence"})

    if "Data Centers/AI" in final_categories:
        if not _hits(text, DC_AI_EVIDENCE_TERMS):
            final_categories.remove("Data Centers/AI")
            dropped.append({"category": "Data Centers/AI", "drop_reason": "missing_ai_or_digital_infra_evidence"})

    final_relevant = bool(llm_result.relevant and final_categories)
    notes = "ok" if not dropped else "; ".join(f"{d['category']}:{d['drop_reason']}" for d in dropped)

    return ValidatedResult(
        final_relevant=final_relevant,
        final_categories=final_categories,
        dropped_categories=dropped,
        category_validation_notes=notes,
    )

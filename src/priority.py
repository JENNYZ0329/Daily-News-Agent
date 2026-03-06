from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List
from urllib.parse import urlparse


CORE_SIGNAL_KEYWORDS: Dict[str, List[str]] = {
    "CENTRAL_BANK": [
        "rba", "reserve bank", "fed", "federal reserve", "ecb", "cash rate", "interest rate",
        "inflation", "cpi", "employment", "yield", "statement", "minutes", "governor speech",
        "央行", "利率", "通胀", "会议纪要", "行长讲话",
    ],
    "FIN_REG": [
        "asic", "apra", "basel", "aml", "anti-money laundering", "sanction", "capital requirement",
        "lending rule", "prudential", "监管", "反洗钱", "制裁", "资本充足率", "贷款规则",
    ],
    "CREDIT_FIN": [
        "loan", "loaning", "lending", "financing", "refinancing", "syndicated", "credit spread", "default",
        "infrastructure debt", "project finance", "infrastructure financing",
        "信贷", "融资", "再融资", "银团", "违约",
    ],
    "BANK_EARNINGS": [
        "earnings", "profit", "nim", "impairment", "cba", "nab", "wbc", "anz", "财报", "利润", "净息差", "减值",
    ],
    "CAPITAL_MARKETS": [
        "bond issuance", "ipo", "m&a", "private equity", "fundraising", "listing", "债券发行", "并购", "私募股权", "募资", "上市",
    ],
    "INFRA_AI": [
        "data center", "data centre", "digital center", "digital centre", "hyperscale", "grid", "power demand",
        "ai capex", "semiconductor", "cloud", "compute", "gpu", "digital infrastructure",
        "数据中心", "超大规模", "电网", "电力需求", "ai资本开支", "半导体", "算力",
    ],
}

POLITICS_NOISE_TERMS = [
    "election", "minister", "parliament", "hearing", "scandal", "appointment", "campaign",
    "elections", "议会", "部长", "选举", "丑闻", "任命", "直播", "人事",
]

CRIME_NOISE_TERMS = [
    "murder", "missing", "arrested", "police", "cartel", "suspect", "trial", "court", "killed",
    "谋杀", "失踪", "被捕", "警方", "贩毒集团", "嫌疑人", "审判", "法院", "枪击",
]

FIN_CRIME_EXCEPTION_TERMS = [
    "aml", "money laundering", "financial crime", "fraud", "scam", "market manipulation", "insider trading",
    "反洗钱", "金融犯罪", "诈骗", "市场操纵", "内幕交易",
]

TIER_0_SOURCE_TERMS = [
    "rba", "apra", "asic", "treasury", "federal reserve", "ecb", "bis", "imf", "world bank",
]

TIER_1_SOURCE_TERMS = [
    "reuters", "afr", "financial times", "bloomberg", "wsj", "wall street journal", "nikkei",
]

TIER_0_DOMAINS = [
    "rba.gov.au", "apra.gov.au", "asic.gov.au", "treasury.gov.au", "federalreserve.gov", "ecb.europa.eu", "bis.org",
]

TIER_1_DOMAINS = [
    "reuters.com", "afr.com", "ft.com", "bloomberg.com", "wsj.com", "nikkei.com",
]


@dataclass
class PriorityAssessment:
    domain_relevant: bool
    must_include: bool
    priority_tier: int
    priority_score: float
    bank_relevance: float
    market_impact: float
    recency_score: float
    source_tier: int
    reason_codes: List[str]
    evidence: Dict[str, List[str]]
    penalties: Dict[str, float]

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)


def _text(item: Any) -> str:
    return f"{getattr(item, 'title', '')} {getattr(item, 'summary', '')}".lower()


def _hits(text: str, terms: List[str], cap: int = 8) -> List[str]:
    hits = [t for t in terms if t in text]
    return hits[:cap]


def get_source_tier(source: str, link: str) -> int:
    src = (source or "").lower()
    domain = (urlparse(link).netloc or "").lower()
    if any(t in src for t in TIER_0_SOURCE_TERMS) or any(d in domain for d in TIER_0_DOMAINS):
        return 0
    if any(t in src for t in TIER_1_SOURCE_TERMS) or any(d in domain for d in TIER_1_DOMAINS):
        return 1
    return 2


def detect_core_signals(text: str) -> List[str]:
    signals: List[str] = []
    for signal, terms in CORE_SIGNAL_KEYWORDS.items():
        if _hits(text, terms, cap=1):
            signals.append(signal)
    return signals


def noise_penalty(text: str, snippet: str) -> Dict[str, float]:
    has_fin_crime_exception = bool(_hits(text, FIN_CRIME_EXCEPTION_TERMS, cap=1))
    politics_hits = _hits(text, POLITICS_NOISE_TERMS)
    crime_hits = _hits(text, CRIME_NOISE_TERMS)
    politics_noise = min(2.5, 0.6 * len(politics_hits))
    crime_noise = 0.0 if has_fin_crime_exception else min(3.0, 0.8 * len(crime_hits))
    thin_snippet = 1.2 if len((snippet or "").strip()) < 200 else 0.0
    return {
        "politics_noise": round(politics_noise, 3),
        "crime_noise": round(crime_noise, 3),
        "thin_snippet": round(thin_snippet, 3),
    }


def _recency_score(item: Any) -> float:
    published = getattr(item, "published_utc", None)
    if not published:
        return 2.0
    if isinstance(published, datetime):
        age_h = (datetime.now(timezone.utc) - published).total_seconds() / 3600.0
        if age_h <= 6:
            return 10.0
        if age_h <= 24:
            return 7.0
        if age_h <= 48:
            return 4.0
    return 2.0


def _section_from_signals(signals: List[str], reason_codes: List[str]) -> str:
    if "CENTRAL_BANK" in signals:
        return "Macro / Rates"
    if "FIN_REG" in signals:
        return "Regulation"
    if "CREDIT_FIN" in signals or "BANK_EARNINGS" in signals:
        return "Banking / Credit"
    if "CAPITAL_MARKETS" in signals:
        return "Markets (Equities/FX/Commodities)"
    if "INFRA_AI" in signals:
        return "Data Centers / AI / Digital Infrastructure"
    if any(code in reason_codes for code in ["GEO_RISK", "ENERGY_RISK", "SHIPPING_RISK"]):
        return "Risk Watch (geopolitics/shipping/energy volatility)"
    return "Markets (Equities/FX/Commodities)"


def assess_priority(item: Any) -> PriorityAssessment:
    text = _text(item)
    snippet = str(getattr(item, "summary", "") or "")
    source = str(getattr(item, "source", "") or "")
    link = str(getattr(item, "url", "") or "")

    signals = detect_core_signals(text)
    penalties = noise_penalty(text, snippet)
    source_tier = get_source_tier(source, link)

    matched_keywords: List[str] = []
    for terms in CORE_SIGNAL_KEYWORDS.values():
        for hit in _hits(text, terms):
            if hit not in matched_keywords:
                matched_keywords.append(hit)

    matched_entities = list(getattr(item, "entities", []) or [])[:8]
    matched_sources = [source] if source else []

    reason_codes: List[str] = signals[:]
    if penalties["politics_noise"] >= 1.2:
        reason_codes.append("NOISE_POLITICS")
    if penalties["crime_noise"] >= 1.6:
        reason_codes.append("NOISE_CRIME")
    if penalties["thin_snippet"] > 0:
        reason_codes.append("THIN_SNIPPET")

    has_core = bool(signals)
    has_fin_crime_exception = bool(_hits(text, FIN_CRIME_EXCEPTION_TERMS, cap=1))

    if (penalties["crime_noise"] >= 1.6 or penalties["politics_noise"] >= 1.8) and not has_core and not has_fin_crime_exception:
        reason_codes.append("NOISE_DROP")
        return PriorityAssessment(
            domain_relevant=False,
            must_include=False,
            priority_tier=4,
            priority_score=0.0,
            bank_relevance=0.0,
            market_impact=0.0,
            recency_score=0.0,
            source_tier=source_tier,
            reason_codes=reason_codes,
            evidence={
                "matched_keywords": matched_keywords[:8],
                "matched_entities": matched_entities,
                "matched_sources": matched_sources,
            },
            penalties=penalties,
        )

    bank_relevance = 0.0
    market_impact = 0.0

    weights = {
        "CENTRAL_BANK": (4.0, 3.0),
        "FIN_REG": (4.0, 2.5),
        "CREDIT_FIN": (3.5, 2.5),
        "BANK_EARNINGS": (3.5, 3.0),
        "CAPITAL_MARKETS": (3.0, 3.5),
        "INFRA_AI": (2.5, 2.0),
    }
    for s in signals:
        b, m = weights.get(s, (0.0, 0.0))
        bank_relevance += b
        market_impact += m

    bank_relevance = min(10.0, bank_relevance)
    market_impact = min(10.0, market_impact)
    recency_score = _recency_score(item)

    must_include = False
    if ("CENTRAL_BANK" in signals or "FIN_REG" in signals) and source_tier <= 1:
        must_include = True
        reason_codes.append("MUST_INCLUDE")

    if not has_core and has_fin_crime_exception:
        reason_codes.append("FIN_CRIME_EXCEPTION")
        bank_relevance = max(bank_relevance, 3.0)
        market_impact = max(market_impact, 2.0)

    if "CENTRAL_BANK" in signals or "FIN_REG" in signals:
        priority_tier = 0 if source_tier <= 1 else 1
    elif "BANK_EARNINGS" in signals or "CREDIT_FIN" in signals or "CAPITAL_MARKETS" in signals:
        priority_tier = 1
    elif "INFRA_AI" in signals or "FX" in text or "commodity" in text:
        priority_tier = 2
    else:
        priority_tier = 3

    penalty_total = penalties["politics_noise"] + penalties["crime_noise"] + penalties["thin_snippet"]
    priority_score = (
        bank_relevance * 0.45
        + market_impact * 0.25
        + recency_score * 0.15
        + (3 - source_tier) * 0.15
        - penalty_total
    )
    priority_score = round(max(0.0, priority_score), 4)

    domain_relevant = has_core or has_fin_crime_exception or priority_score >= 1.5
    if not domain_relevant:
        priority_tier = 4
        reason_codes.append("LOW_RELEVANCE_DROP")

    if "CENTRAL_BANK" in signals:
        reason_codes.extend(["RBA_OR_CENTRAL_BANK", "RATE_PATH"])
    if "FIN_REG" in signals:
        reason_codes.append("REGULATORY_SIGNAL")

    return PriorityAssessment(
        domain_relevant=domain_relevant,
        must_include=must_include,
        priority_tier=priority_tier,
        priority_score=priority_score,
        bank_relevance=round(bank_relevance, 3),
        market_impact=round(market_impact, 3),
        recency_score=round(recency_score, 3),
        source_tier=source_tier,
        reason_codes=list(dict.fromkeys(reason_codes)),
        evidence={
            "matched_keywords": matched_keywords[:8],
            "matched_entities": matched_entities,
            "matched_sources": matched_sources,
        },
        penalties=penalties,
    )


def section_from_priority(assessment: PriorityAssessment, item: Any) -> str:
    text = _text(item)
    signals = detect_core_signals(text)
    return _section_from_signals(signals, assessment.reason_codes)

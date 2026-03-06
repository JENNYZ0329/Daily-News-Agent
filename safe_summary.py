from __future__ import annotations

import json
import re
from typing import Dict


def _extract_numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:[\.,]\d+)?", text))


def validate_numbers_only_from_input(output_text: str, input_text: str) -> bool:
    """Reject generated numbers that are absent from source title+snippet."""
    out_nums = _extract_numbers(output_text)
    in_nums = _extract_numbers(input_text)
    return out_nums.issubset(in_nums)


def fallback_summary(title: str, category: str) -> Dict[str, str]:
    why_map = {
        "Macro / Rates": "Signals potential policy and funding-cost direction for balance sheet planning.",
        "Regulation": "May alter compliance priorities, reporting timelines, and supervisory expectations.",
        "Banking / Credit": "Could affect credit quality, loan demand, pricing discipline, and capital focus.",
        "Markets (Equities/FX/Commodities)": "Impacts market sentiment, hedging posture, and client risk appetite.",
        "Data Centers / AI / Digital Infrastructure": "May influence infrastructure demand, capex cycles, and digital financing themes.",
        "China Watch": "Relevant for China-linked exposures, trade channels, and regional growth assumptions.",
        "Risk Watch (geopolitics/shipping/energy volatility)": "Could raise volatility, disrupt flows, and shift near-term risk controls.",
    }
    return {
        "one_liner": f"{title}",
        "why_matters": why_map.get(category, "Could influence risk conditions, pricing, and near-term client decisions."),
        "one_liner_cn": "",
    }


def _contains_chinese(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text))


def _translate_to_mandarin(client, text: str) -> str:
    prompt = (
        "Translate the following line into professional Simplified Chinese.\n"
        "Do not add facts. Keep meaning unchanged. Keep under 26 Chinese characters when possible.\n"
        f"Text: {text}\n"
        "Return only the translated line."
    )
    try:
        response = client.responses.create(model="gpt-4.1-mini", input=prompt, timeout=20)
        return response.output_text.strip()
    except Exception:
        return ""


def summarise_item(client, title: str, snippet: str, category: str, bilingual: bool = False) -> Dict[str, str]:
    source_text = f"Title: {title}\nSnippet: {snippet}"
    if len(snippet.strip()) < 200:
        fallback = fallback_summary(title, category)
        if bilingual:
            fallback["one_liner_cn"] = title if _contains_chinese(title) else _translate_to_mandarin(client, fallback["one_liner"])
        return fallback

    prompt = (
        "You are preparing an internal banking market-intelligence brief.\n"
        "Use ONLY the provided title and snippet. Do not invent facts, actors, numbers, or causes.\n"
        "Return strict JSON with keys: one_liner, why_matters, one_liner_cn.\n"
        "Rules:\n"
        "- one_liner: <= 24 words, neutral factual phrasing.\n"
        "- why_matters: <= 22 words, practical banking impact, no speculation.\n"
        "- one_liner_cn: short professional Simplified Chinese translation of one_liner; empty string if bilingual disabled.\n"
        "- If evidence is thin, restate the headline neutrally and keep why_matters generic.\n"
        f"- bilingual enabled: {'yes' if bilingual else 'no'}.\n\n"
        f"Category: {category}\n"
        f"{source_text}\n"
    )

    try:
        response = client.responses.create(model="gpt-4.1-mini", input=prompt, timeout=35)
        text = response.output_text.strip()
        payload = json.loads(text)
        one_liner = str(payload.get("one_liner", "")).strip()
        why_matters = str(payload.get("why_matters", "")).strip()
        one_liner_cn = str(payload.get("one_liner_cn", "")).strip() if bilingual else ""
        if not one_liner or not why_matters:
            fallback = fallback_summary(title, category)
            if bilingual:
                fallback["one_liner_cn"] = title if _contains_chinese(title) else _translate_to_mandarin(client, fallback["one_liner"])
            return fallback

        validation_text = f"{one_liner}\n{why_matters}\n{one_liner_cn}".strip()
        if not validate_numbers_only_from_input(validation_text, source_text):
            fallback = fallback_summary(title, category)
            if bilingual:
                fallback["one_liner_cn"] = title if _contains_chinese(title) else _translate_to_mandarin(client, fallback["one_liner"])
            return fallback

        if bilingual and not one_liner_cn:
            one_liner_cn = title if _contains_chinese(title) else _translate_to_mandarin(client, one_liner)

        return {
            "one_liner": one_liner,
            "why_matters": why_matters,
            "one_liner_cn": one_liner_cn,
        }
    except Exception:
        fallback = fallback_summary(title, category)
        if bilingual:
            fallback["one_liner_cn"] = title if _contains_chinese(title) else _translate_to_mandarin(client, fallback["one_liner"])
        return fallback

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Dict, Iterable, List

SECTION_ORDER = [
    "Macro / Rates",
    "Regulation",
    "Banking / Credit",
    "Markets (Equities/FX/Commodities)",
    "Data Centers / AI / Digital Infrastructure",
    "China Watch",
    "Risk Watch (geopolitics/shipping/energy volatility)",
]


def classify_section(item: object) -> str:
    title = getattr(item, "title", "").lower()
    topics = set(getattr(item, "topics", []) or [])
    entities = set(getattr(item, "entities", []) or [])

    if {"macro", "policy"} & topics:
        return "Macro / Rates"
    if {"csrc", "cbirc", "pboc", "fed", "ecb"} & entities or "regulat" in title:
        return "Regulation"
    if "banking" in topics or {"cmb", "icbc", "ccb", "abc", "boc"} & entities:
        return "Banking / Credit"
    if {"markets", "commodities", "crypto"} & topics:
        return "Markets (Equities/FX/Commodities)"
    if {"tech", "fintech"} & topics or "data center" in title or "semiconductor" in title or "ai" in title:
        return "Data Centers / AI / Digital Infrastructure"
    if "china" in title or getattr(item, "language", "") == "zh":
        return "China Watch"
    if {"geopolitics", "energy", "supply_chain"} & topics:
        return "Risk Watch (geopolitics/shipping/energy volatility)"
    return "Markets (Equities/FX/Commodities)"


def overall_market_tone(items: Iterable[object]) -> str:
    scores = [float(getattr(i, "score_total", 0.0)) for i in items]
    if not scores:
        return "Neutral"
    avg = sum(scores) / len(scores)
    if avg >= 5.0:
        return "Cautious"
    if avg <= 2.5:
        return "Positive"
    return "Neutral"


def primary_watch(items: List[object]) -> str:
    if not items:
        return "No dominant theme."
    top = max(items, key=lambda x: float(getattr(x, "score_total", 0.0)))
    section = getattr(top, "category", "Markets (Equities/FX/Commodities)")
    entities = getattr(top, "entities", []) or []
    if entities:
        return f"{section} / {entities[0].upper()}"
    return section


def render_brief(items: List[object], melbourne_date: str, generated_at: str, bilingual: bool = False) -> str:
    """Deterministic bank-brief renderer for CMB V2 output."""
    sectioned: Dict[str, List[object]] = defaultdict(list)
    for item in items:
        section = getattr(item, "category", None) or classify_section(item)
        sectioned[section].append(item)

    lines: List[str] = [
        "CMB Melbourne – Internal Use Only",
        "Automated Market Intelligence Brief",
        f"Date: {melbourne_date} (Australia/Melbourne)",
        "",
    ]

    for section in SECTION_ORDER:
        section_items = sectioned.get(section, [])
        if not section_items:
            continue
        lines.append(section)
        for item in section_items:
            one_liner = getattr(item, "one_liner", "").strip() or getattr(item, "title", "").strip()
            why_matters = getattr(item, "why_matters", "").strip() or "Could influence near-term risk settings and client positioning."
            lines.append(f"• [{item.source}] {item.title} — {one_liner} ({item.url})")
            if bilingual:
                one_liner_cn = getattr(item, "one_liner_cn", "").strip()
                if one_liner_cn:
                    lines.append(f"CN: {one_liner_cn}")
            lines.append(f"Why it matters: {why_matters}")
        lines.append("")

    lines.append(f"Overall Market Tone: {overall_market_tone(items)}")
    lines.append(f"Primary Watch: {primary_watch(items)}")
    lines.append(f"Generated at: {generated_at}")
    return "\n".join(lines).strip()


def split_by_sections(text: str, max_len: int = 1400) -> List[str]:
    if len(text) <= max_len:
        return [text]

    lines = text.splitlines()
    section_headers = set(SECTION_ORDER)

    chunks: List[str] = []
    current: List[str] = []

    def flush() -> None:
        if current:
            chunks.append("\n".join(current).strip())
            current.clear()

    i = 0
    while i < len(lines):
        line = lines[i]
        block = [line]
        if line in section_headers:
            j = i + 1
            while j < len(lines) and lines[j] not in section_headers and not lines[j].startswith("Overall Market Tone:"):
                block.append(lines[j])
                j += 1
            i = j - 1
        block_text = "\n".join(block).strip()

        if not block_text:
            i += 1
            continue

        candidate = "\n".join(current + [block_text]).strip() if current else block_text
        if len(candidate) <= max_len:
            current.append(block_text)
        else:
            flush()
            if len(block_text) <= max_len:
                current.append(block_text)
            else:
                # fallback to line-level split for oversized block
                words = block_text.split("\n")
                sub: List[str] = []
                for w in words:
                    proposal = "\n".join(sub + [w]).strip() if sub else w
                    if len(proposal) <= max_len:
                        sub.append(w)
                    else:
                        if sub:
                            chunks.append("\n".join(sub).strip())
                        sub = [w]
                if sub:
                    chunks.append("\n".join(sub).strip())
        i += 1

    flush()
    return [c for c in chunks if c]


def append_trailing_line_to_messages(
    messages: List[str],
    trailing_line: str,
    max_len: int = 1400,
) -> List[str]:
    """Append a short trailing line to the last chunk, or create a new chunk if needed."""
    line = trailing_line.strip()
    if not line:
        return messages

    out = [m for m in messages if m]
    if not out:
        return [line]

    last = out[-1].rstrip()
    if line in last:
        return out

    candidate = (last + "\n\n" + line).strip()
    if len(candidate) <= max_len:
        out[-1] = candidate
    else:
        out.append(line)
    return out

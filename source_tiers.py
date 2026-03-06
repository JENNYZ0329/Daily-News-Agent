from __future__ import annotations

import json
import os
from typing import Dict


TIER_0_KEYWORDS = [
    "rba",
    "reserve bank of australia",
    "apra",
    "asic",
    "treasury",
    "federal reserve",
    "fed",
    "ecb",
    "european central bank",
    "pboc",
    "people's bank of china",
    "csrc",
    "cbirc",
]

TIER_1_KEYWORDS = [
    "reuters",
    "afr",
    "financial times",
    "ft",
    "bloomberg",
    "wall street journal",
    "wsj",
    "nikkei",
    "cnbc",
]


def _load_overrides() -> Dict[str, int]:
    raw = os.getenv("SOURCE_TIER_OVERRIDES", "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    out: Dict[str, int] = {}
    for key, value in data.items():
        try:
            tier = int(value)
        except (TypeError, ValueError):
            continue
        if tier < 0:
            tier = 0
        if tier > 2:
            tier = 2
        out[str(key).strip().lower()] = tier
    return out


def get_source_tier(source: str) -> int:
    """Map source to tier: 0 (official), 1 (tier-1 business media), 2 (other)."""
    source_norm = source.strip().lower()
    overrides = _load_overrides()
    if source_norm in overrides:
        return overrides[source_norm]

    if any(k in source_norm for k in TIER_0_KEYWORDS):
        return 0
    if any(k in source_norm for k in TIER_1_KEYWORDS):
        return 1
    return 2

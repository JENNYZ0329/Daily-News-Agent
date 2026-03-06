from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import List, Optional, Sequence, Tuple

try:
    from rapidfuzz import fuzz  # type: ignore
except Exception:  # pragma: no cover - optional dependency
    fuzz = None


@dataclass
class ClusteredItem:
    item: object
    story_hash: str


def normalize_title(title: str) -> str:
    text = re.sub(r"[^a-z0-9\s]", " ", title.lower())
    text = re.sub(r"\s+", " ", text).strip()
    stop_words = {"the", "a", "an", "and", "or", "of", "to", "in", "for", "on"}
    tokens = [t for t in text.split(" ") if t not in stop_words]
    return " ".join(tokens[:20])


def similarity_ratio(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if fuzz is not None:
        return float(fuzz.ratio(a, b))
    return SequenceMatcher(a=a, b=b).ratio() * 100.0


def _primary_entity(item: object) -> str:
    entities = getattr(item, "entities", []) or []
    return entities[0] if entities else "none"


def _published_ts(item: object) -> float:
    published = getattr(item, "published_utc", None)
    if not published:
        return 0.0
    if isinstance(published, datetime):
        return published.timestamp()
    return 0.0


def build_story_hash(title_norm: str, primary_entity: str, category: str) -> str:
    raw = f"{title_norm}|{primary_entity}|{category}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:16]


def cluster_near_duplicates(items: Sequence[object], similarity_threshold: float = 90.0) -> List[ClusteredItem]:
    """Cluster near-duplicate stories and keep the strongest representative."""
    clusters: List[List[object]] = []

    for item in items:
        title_norm = normalize_title(getattr(item, "title", ""))
        entity = _primary_entity(item)
        category = getattr(item, "category", "General")
        placed = False
        for cluster in clusters:
            anchor = cluster[0]
            anchor_title = normalize_title(getattr(anchor, "title", ""))
            anchor_entity = _primary_entity(anchor)
            anchor_category = getattr(anchor, "category", "General")
            similar = similarity_ratio(title_norm, anchor_title) >= similarity_threshold
            same_entity_category = entity != "none" and entity == anchor_entity and category == anchor_category
            if similar or same_entity_category:
                cluster.append(item)
                placed = True
                break
        if not placed:
            clusters.append([item])

    representatives: List[ClusteredItem] = []
    for cluster in clusters:
        # best representative using source tier + recency + score
        best = sorted(
            cluster,
            key=lambda x: (
                getattr(x, "source_tier", 2),
                -float(getattr(x, "score_total", 0.0)),
                -_published_ts(x),
            ),
        )[0]

        norm_titles = [normalize_title(getattr(c, "title", "")) for c in cluster]
        canonical = sorted(t for t in norm_titles if t)[0] if any(norm_titles) else normalize_title(getattr(best, "title", ""))
        story_hash = build_story_hash(
            canonical,
            _primary_entity(best),
            getattr(best, "category", "General"),
        )
        representatives.append(ClusteredItem(item=best, story_hash=story_hash))

    return representatives

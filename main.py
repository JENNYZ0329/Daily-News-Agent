#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import time
import calendar
import html
import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import feedparser
import yaml
from dateutil import parser as date_parser
from dotenv import load_dotenv
from openai import OpenAI
from twilio.rest import Client as TwilioClient
from zoneinfo import ZoneInfo
from brief import (
    SECTION_ORDER,
    append_trailing_line_to_messages,
    classify_section,
    render_brief,
    split_by_sections,
)
from contacts_store import (
    contact_due_now,
    list_contact_profiles as load_contact_profiles,
    mark_contact_sent_now,
    normalize_contacts,
    parse_recipients as parse_contact_recipients,
)
from safe_summary import summarise_item
from source_tiers import get_source_tier
from story_dedupe import cluster_near_duplicates, normalize_title
from src.classify import (
    classify_with_llm,
    domain_gate,
    infer_categories_from_rules,
    map_to_section,
    validate_category_consistency,
)
from src.priority import PriorityAssessment, assess_priority, section_from_priority


@dataclass
class FeedItem:
    """Normalized RSS item used throughout the pipeline."""
    title: str
    url: str
    source: str
    published_utc: Optional[datetime]
    summary: str
    language: str
    entities: List[str]
    topics: List[str]
    category: str = "Markets (Equities/FX/Commodities)"
    source_tier: int = 2
    score_total: float = 0.0
    score_breakdown: Dict[str, float] | None = None
    one_liner: str = ""
    one_liner_cn: str = ""
    why_matters: str = ""
    story_hash: str = ""
    gate_pass: bool = True
    gate_mode: str = "soft"
    gate_reject_reason: str = ""
    llm_categories: List[str] | None = None
    llm_confidence: float = 0.0
    final_categories: List[str] | None = None
    evidence_matched_phrases: List[str] | None = None
    category_validation_notes: str = ""
    priority_assessment_json: str = ""
    priority_tier: int = 4
    priority_score: float = 0.0
    reason_codes: List[str] | None = None
    must_include: bool = False


def log(message: str) -> None:
    print(message, flush=True)


def env_flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def resolve_storage_dir() -> str:
    """Pick storage directory, honoring STORAGE_DIR and legacy 'storage '."""
    env_dir = os.getenv("STORAGE_DIR", "").strip()
    if env_dir:
        os.makedirs(env_dir, exist_ok=True)
        return env_dir
    preferred = "storage"
    legacy = "storage "
    if os.path.isdir(preferred):
        return preferred
    if os.path.isdir(legacy):
        log("Note: using legacy directory 'storage ' (with trailing space).")
        return legacy
    os.makedirs(preferred, exist_ok=True)
    return preferred


def db_path(storage_dir: str) -> str:
    return os.path.join(storage_dir, "news_agent.db")


def init_db(storage_dir: str) -> None:
    """Initialize SQLite storage for audit + dedupe."""
    path = db_path(storage_dir)
    with sqlite3.connect(path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS articles (
                url TEXT PRIMARY KEY,
                title TEXT,
                source TEXT,
                published_utc TEXT,
                summary TEXT,
                language TEXT,
                entities TEXT,
                topics TEXT,
                inserted_utc TEXT,
                category TEXT,
                source_tier INTEGER,
                score_total REAL,
                score_breakdown TEXT,
                story_hash TEXT,
                gate_pass INTEGER,
                gate_reject_reason TEXT,
                llm_categories TEXT,
                llm_confidence REAL,
                final_categories TEXT,
                evidence_matched_phrases TEXT,
                category_validation_notes TEXT,
                priority_assessment_json TEXT,
                priority_tier INTEGER,
                priority_score REAL,
                reason_codes TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sent_urls (
                url TEXT PRIMARY KEY,
                sent_utc TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sent_stories (
                story_hash TEXT PRIMARY KEY,
                sent_utc TEXT
            )
            """
        )
        migrate_articles_schema(conn)


def migrate_articles_schema(conn: sqlite3.Connection) -> None:
    """Safe column migration for existing SQLite files."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(articles)").fetchall()}
    additions = [
        ("category", "TEXT"),
        ("source_tier", "INTEGER"),
        ("score_total", "REAL"),
        ("score_breakdown", "TEXT"),
        ("story_hash", "TEXT"),
        ("gate_pass", "INTEGER"),
        ("gate_reject_reason", "TEXT"),
        ("llm_categories", "TEXT"),
        ("llm_confidence", "REAL"),
        ("final_categories", "TEXT"),
        ("evidence_matched_phrases", "TEXT"),
        ("category_validation_notes", "TEXT"),
        ("priority_assessment_json", "TEXT"),
        ("priority_tier", "INTEGER"),
        ("priority_score", "REAL"),
        ("reason_codes", "TEXT"),
    ]
    for column, col_type in additions:
        if column not in columns:
            conn.execute(f"ALTER TABLE articles ADD COLUMN {column} {col_type}")

#------- sent 
def migrate_sent_urls(storage_dir: str) -> None:
    """One-way import of legacy sent_urls.json into SQLite."""
    sent_path = os.path.join(storage_dir, "sent_urls.json")
    if not os.path.exists(sent_path):
        return
    try:
        with open(sent_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError:
        return
    if not isinstance(data, list) or not data:
        return
    now = datetime.now(timezone.utc).isoformat()
    path = db_path(storage_dir)
    with sqlite3.connect(path) as conn:
        conn.executemany(
            "INSERT OR IGNORE INTO sent_urls (url, sent_utc) VALUES (?, ?)",
            [(str(u), now) for u in data],
        )


def store_articles(storage_dir: str, items: List[FeedItem]) -> None:
    """Persist normalized items for audit/reprocessing."""
    if not items:
        return
    path = db_path(storage_dir)
    now = datetime.now(timezone.utc).isoformat()
    rows = []
    for item in items:
        rows.append(
            (
                item.url,
                item.title,
                item.source,
                item.published_utc.isoformat() if item.published_utc else None,
                item.summary,
                item.language,
                ",".join(item.entities),
                ",".join(item.topics),
                now,
                item.category,
                item.source_tier,
                item.score_total,
                json.dumps(item.score_breakdown or {}, ensure_ascii=False),
                item.story_hash,
                1 if item.gate_pass else 0,
                item.gate_reject_reason,
                json.dumps(item.llm_categories or [], ensure_ascii=False),
                item.llm_confidence,
                json.dumps(item.final_categories or [], ensure_ascii=False),
                json.dumps(item.evidence_matched_phrases or [], ensure_ascii=False),
                item.category_validation_notes,
                item.priority_assessment_json,
                item.priority_tier,
                item.priority_score,
                json.dumps(item.reason_codes or [], ensure_ascii=False),
            )
        )
    with sqlite3.connect(path) as conn:
        conn.executemany(
            """
            INSERT OR IGNORE INTO articles
            (url, title, source, published_utc, summary, language, entities, topics, inserted_utc, category, source_tier, score_total, score_breakdown, story_hash, gate_pass, gate_reject_reason, llm_categories, llm_confidence, final_categories, evidence_matched_phrases, category_validation_notes, priority_assessment_json, priority_tier, priority_score, reason_codes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        conn.executemany(
            """
            UPDATE articles
            SET category = ?,
                source_tier = ?,
                score_total = ?,
                score_breakdown = ?,
                story_hash = ?,
                gate_pass = ?,
                gate_reject_reason = ?,
                llm_categories = ?,
                llm_confidence = ?,
                final_categories = ?,
                evidence_matched_phrases = ?,
                category_validation_notes = ?,
                priority_assessment_json = ?,
                priority_tier = ?,
                priority_score = ?,
                reason_codes = ?
            WHERE url = ?
            """,
            [
                (
                    item.category,
                    item.source_tier,
                    item.score_total,
                    json.dumps(item.score_breakdown or {}, ensure_ascii=False),
                    item.story_hash,
                    1 if item.gate_pass else 0,
                    item.gate_reject_reason,
                    json.dumps(item.llm_categories or [], ensure_ascii=False),
                    item.llm_confidence,
                    json.dumps(item.final_categories or [], ensure_ascii=False),
                    json.dumps(item.evidence_matched_phrases or [], ensure_ascii=False),
                    item.category_validation_notes,
                    item.priority_assessment_json,
                    item.priority_tier,
                    item.priority_score,
                    json.dumps(item.reason_codes or [], ensure_ascii=False),
                    item.url,
                )
                for item in items
            ],
        )


def load_sent_urls(storage_dir: str) -> List[str]:
    """Load URLs that have already been sent to avoid repeats."""
    path = db_path(storage_dir)
    if not os.path.exists(path):
        return []
    with sqlite3.connect(path) as conn:
        rows = conn.execute("SELECT url FROM sent_urls").fetchall()
    return [r[0] for r in rows]


def save_sent_urls(storage_dir: str, urls: List[str]) -> None:
    """Persist sent URLs (deduped) for future runs."""
    if not urls:
        return
    now = datetime.now(timezone.utc).isoformat()
    path = db_path(storage_dir)
    with sqlite3.connect(path) as conn:
        conn.executemany(
            "INSERT OR IGNORE INTO sent_urls (url, sent_utc) VALUES (?, ?)",
            [(u, now) for u in set(urls)],
        )


def load_sent_story_hashes(storage_dir: str) -> List[str]:
    path = db_path(storage_dir)
    if not os.path.exists(path):
        return []
    with sqlite3.connect(path) as conn:
        rows = conn.execute("SELECT story_hash FROM sent_stories").fetchall()
    return [r[0] for r in rows if r and r[0]]


def save_sent_story_hashes(storage_dir: str, hashes: List[str]) -> None:
    if not hashes:
        return
    now = datetime.now(timezone.utc).isoformat()
    path = db_path(storage_dir)
    with sqlite3.connect(path) as conn:
        conn.executemany(
            "INSERT OR IGNORE INTO sent_stories (story_hash, sent_utc) VALUES (?, ?)",
            [(h, now) for h in set(hashes) if h],
        )


def save_latest_bulletin(
    storage_dir: str,
    bulletin: str,
    candidate_urls: List[str],
    *,
    story_hashes: Optional[List[str]] = None,
) -> None:
    """Store the latest bulletin and candidate URLs for the WhatsApp reply flow."""
    bulletin_path = os.path.join(storage_dir, "latest_bulletin.txt")
    urls_path = os.path.join(storage_dir, "latest_urls.json")
    meta_path = os.path.join(storage_dir, "latest_meta.json")
    with open(bulletin_path, "w", encoding="utf-8") as f:
        f.write(bulletin)
    with open(urls_path, "w", encoding="utf-8") as f:
        json.dump(candidate_urls, f, indent=2)
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "generated_utc": datetime.now(timezone.utc).isoformat(),
                "story_hashes": [h for h in (story_hashes or []) if h],
            },
            f,
            indent=2,
        )


def load_latest_bulletin(storage_dir: str) -> Tuple[Optional[str], List[str]]:
    """Load the most recent bulletin and its candidate URLs."""
    bulletin_path = os.path.join(storage_dir, "latest_bulletin.txt")
    urls_path = os.path.join(storage_dir, "latest_urls.json")
    if not os.path.exists(bulletin_path):
        return None, []
    try:
        with open(bulletin_path, "r", encoding="utf-8") as f:
            bulletin = f.read().strip()
    except OSError:
        return None, []
    candidate_urls: List[str] = []
    if os.path.exists(urls_path):
        try:
            with open(urls_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                candidate_urls = [str(u) for u in data]
        except json.JSONDecodeError:
            candidate_urls = []
    return bulletin, candidate_urls


def load_latest_story_hashes(storage_dir: str) -> List[str]:
    meta_path = os.path.join(storage_dir, "latest_meta.json")
    if not os.path.exists(meta_path):
        return []
    try:
        with open(meta_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return []
    hashes = data.get("story_hashes", []) if isinstance(data, dict) else []
    if not isinstance(hashes, list):
        return []
    return [str(h) for h in hashes if str(h).strip()]


def read_sources(path: str) -> List[Dict[str, str]]:
    """Read RSS sources from yaml file."""
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or []
    if not isinstance(data, list):
        raise ValueError("rss_sources.yaml must be a list of {url, source}")
    sources: List[Dict[str, str]] = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        url = str(entry.get("url", "")).strip()
        source = str(entry.get("source", "")).strip()
        if url:
            sources.append({"url": url, "source": source or url})
    return sources


def read_source_quality(path: str) -> Dict[str, float]:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        if not isinstance(data, dict):
            return {}
        return {str(k): float(v) for k, v in data.items()}
    except Exception as exc:
        log(f"Failed to read {path}: {exc}")
        return {}


def parse_published(entry: Any) -> Optional[datetime]:
    """Best-effort parse for published/updated timestamps to UTC."""
    for key in ("published_parsed", "updated_parsed"):
        value = getattr(entry, key, None)
        if value:
            try:
                return datetime.fromtimestamp(calendar.timegm(value), tz=timezone.utc)
            except (TypeError, ValueError):
                pass
    for key in ("published", "updated"):
        value = getattr(entry, key, None)
        if value:
            try:
                dt = date_parser.parse(value)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(timezone.utc)
            except (ValueError, TypeError):
                pass
    return None

def normalize_item(entry: Any, source: str) -> Optional[FeedItem]:
    """Extract a minimal feed item (title, url, summary, published)."""
    title = clean_text(getattr(entry, "title", None) or "")
    summary = clean_text(getattr(entry, "summary", None) or getattr(entry, "description", None) or "")
    url = (
        getattr(entry, "link", None)
        or getattr(entry, "id", None)
        or getattr(entry, "guid", None)
        or ""
    ).strip()
    if not title or not url:
        return None
    published_utc = parse_published(entry)
    return FeedItem(
        title=title,
        url=url,
        source=source,
        published_utc=published_utc,
        summary=summary,
        language="unknown",
        entities=[],
        topics=[],
    )


def fetch_items(sources: List[Dict[str, str]]) -> List[FeedItem]:
    """Fetch and normalize items from all RSS sources."""
    items: List[FeedItem] = []
    for source in sources:
        url = source["url"]
        name = source["source"]
        parsed = feedparser.parse(url)
        for entry in parsed.entries:
            item = normalize_item(entry, name)
            if item:
                items.append(item)
    return items


def detect_language(text: str) -> str:
    if re.search(r"[\u4e00-\u9fff]", text):
        return "zh"
    return "en"


def clean_text(text: str) -> str:
    if not text:
        return ""
    text = html.unescape(text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def normalize_title_key(title: str) -> str:
    text = re.sub(r"[^a-z0-9\s]", " ", title.lower())
    text = re.sub(r"\s+", " ", text).strip()
    tokens = [t for t in text.split(" ") if t not in {"the", "a", "an", "and", "or", "of", "to"}]
    return " ".join(tokens[:12])


def build_story_hash(item: FeedItem) -> str:
    title_norm = normalize_title(item.title)
    primary_entity = item.entities[0] if item.entities else "none"
    raw = f"{title_norm}|{primary_entity}|{item.category}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:16]


def is_low_value(item: FeedItem) -> bool:
    title = item.title.lower()
    low_value = [
        "photo",
        "gallery",
        "video",
        "podcast",
        "newsletter",
        "opinion",
        "commentary",
        "live blog",
        "watch:",
    ]
    return any(k in title for k in low_value)


def tag_entities(text: str) -> List[str]:
    entities = {
        "pboc": ["people's bank of china", "pboc", "中国人民银行", "央行"],
        "cbirc": ["cbirc", "银保监", "银保监会"],
        "csrc": ["csrc", "证监会"],
        "cmb": ["china merchants bank", "cmb", "招商银行"],
        "icbc": ["industrial and commercial bank of china", "icbc", "工商银行"],
        "ccb": ["china construction bank", "ccb", "建设银行"],
        "boc": ["bank of china", "boc", "中国银行"],
        "abc": ["agricultural bank of china", "abc", "农业银行"],
        "fed": ["federal reserve", "fed"],
        "ecb": ["european central bank", "ecb"],
    }
    matches: List[str] = []
    for key, patterns in entities.items():
        if any(p in text for p in patterns):
            matches.append(key)
    return matches


def tag_topics(text: str) -> List[str]:
    topics = {
        "macro": ["gdp", "inflation", "cpi", "ppi", "growth", "unemployment"],
        "policy": ["rate", "rates", "policy", "regulation", "监管", "政策"],
        "markets": ["stocks", "bonds", "fx", "yuan", "人民币", "equities", "yield"],
        "banking": ["loan", "credit", "npl", "capital", "liquidity", "banking"],
        "real_estate": ["property", "real estate", "developer", "housing", "房地产"],
        "tech": ["ai", "chip", "semiconductor", "cloud", "data center", "software"],
        "fintech": ["fintech", "payments", "digital bank", "wallet"],
        "energy": ["oil", "gas", "lng", "renewable", "solar", "wind","electricity", "power grid", "能源", "原油", "电力"],
        "commodities": ["gold", "silver", "copper", "iron ore", "coal","commodity", "metals", "大宗商品", "黄金"],
        "corporate": ["earnings", "revenue", "profit", "ipo", "merger","acquisition", "m&a", "listing", "财报", "并购", "上市"],
        "geopolitics": ["sanction", "war", "conflict", "tariff","trade war", "外交", "制裁", "地缘政治"],
        "esg": ["esg", "sustainability", "carbon", "net zero","green finance", "碳中和", "绿色金融"],
        "crypto": ["bitcoin", "ethereum", "crypto", "blockchain", "token", "stablecoin", "数字货币", "加密货币"],
        "supply_chain": ["logistics", "shipping", "supply chain", "port", "container", "供应链", "航运"],

    }
    matches: List[str] = []
    for key, patterns in topics.items():
        if any(p in text for p in patterns):
            matches.append(key)
    return matches


def enrich_item(item: FeedItem) -> FeedItem:
    text = f"{item.title} {item.summary}".lower()
    language = detect_language(text)
    entities = tag_entities(text)
    topics = tag_topics(text)
    provisional = FeedItem(
        title=item.title,
        url=item.url,
        source=item.source,
        published_utc=item.published_utc,
        summary=item.summary,
        language=language,
        entities=entities,
        topics=topics,
    )
    category = classify_section(provisional)
    source_tier = get_source_tier(item.source)
    provisional.category = category
    provisional.source_tier = source_tier
    return provisional


def filter_recent(items: List[FeedItem], now_utc: datetime) -> List[FeedItem]:
    """Keep only items within the last 24 hours and with a valid timestamp."""
    cutoff = now_utc - timedelta(hours=24)
    return [item for item in items if item.published_utc is not None and item.published_utc >= cutoff]


def dedupe_items(items: List[FeedItem]) -> List[FeedItem]:
    """Drop duplicate URLs while preserving order."""
    seen: set[str] = set()
    seen_titles: set[str] = set()
    deduped: List[FeedItem] = []
    for item in items:
        if item.url in seen:
            continue
        title_key = normalize_title_key(item.title)
        if title_key and title_key in seen_titles:
            continue
        if title_key:
            seen_titles.add(title_key)
        seen.add(item.url)
        deduped.append(item)
    return deduped


DEFAULT_CANDIDATE_KEYWORDS = [
    "rba",
    "fed",
    "ecb",
    "apra",
    "asic",
    "treasury",
    "rate",
    "inflation",
    "yield",
    "bond",
    "credit",
    "loan",
    "lending",
    "liquidity",
    "bank",
    "capital",
    "regulat",
    "sanction",
    "fx",
    "currency",
    "market",
    "equity",
    "commodit",
    "energy",
    "oil",
    "gas",
    "data center",
    "data centre",
    "datacenter",
    "colocation",
    "hyperscale",
    "ai",
    "chip",
    "semiconductor",
    "融资",
    "信贷",
    "利率",
    "通胀",
    "债券",
    "外汇",
    "汇率",
    "监管",
    "制裁",
    "数据中心",
    "算力",
    "芯片",
]


def _candidate_keywords() -> List[str]:
    raw = os.getenv("CANDIDATE_KEYWORDS", "").strip()
    if not raw:
        return DEFAULT_CANDIDATE_KEYWORDS
    return [k.strip().lower() for k in raw.split(",") if k.strip()]


def _candidate_keyword_hit(item: FeedItem, keywords: List[str]) -> bool:
    text = f"{item.title} {item.summary}".lower()
    return any(k in text for k in keywords)


def limit_candidate_pool(items: List[FeedItem]) -> List[FeedItem]:
    """Aggressively shrink candidates before LLM classification."""
    if not items:
        return []
    per_source_cap = int(os.getenv("MAX_CANDIDATES_PER_SOURCE", "5"))
    global_cap = int(os.getenv("MAX_CANDIDATES_TOTAL", "60"))
    require_keyword = env_flag("REQUIRE_CANDIDATE_KEYWORD", default=True)
    keywords = _candidate_keywords()

    ordered = sorted(
        items,
        key=lambda i: -(i.published_utc.timestamp() if i.published_utc else 0.0),
    )
    source_counts: Dict[str, int] = {}
    selected: List[FeedItem] = []

    for item in ordered:
        if require_keyword and not _candidate_keyword_hit(item, keywords):
            continue
        source_count = source_counts.get(item.source, 0)
        if source_count >= per_source_cap:
            continue
        selected.append(item)
        source_counts[item.source] = source_count + 1
        if len(selected) >= global_cap:
            break
    return selected


def rank_items(items: List[FeedItem]) -> List[FeedItem]:
    """Score items with explainable breakdown for debugging/tuning."""
    hot_keywords = [
        "breaking",
        "surge",
        "plunge",
        "record",
        "crash",
        "probe",
        "ban",
        "resign",
        "resigns",
        "rates",
        "inflation",
        "war",
        "sanction",
        "sanctions",
        "ipo",
        "bank",
        "ai",
        "regulator",
        "lawsuit",
        "merger",
        "acquisition",
        "default",
        "downgrade",
        "upgrade",
    ]
    source_boost = {
        "Financial Times World": 2.0,
        "China Daily China": 1.0,
        "China Daily BizChina": 1.0,
        "中国新闻网 即时新闻": 1.0,
        "中国数字时代 编辑推荐": 1.0,
        "中国数字时代 网事纷呈": 1.0,
        "RBA Media releases": 1.0,
        "RBA Financial Stability Review": 1.0,
        "RBA Speeches": 0.5,
        "RBA Bulletin": 0.5,
    }
    source_quality = {
        "Financial Times World": 1.2,
        "China Daily China": 1.0,
        "China Daily BizChina": 1.0,
        "中国新闻网 即时新闻": 1.0,
        "中国数字时代 编辑推荐": 0.9,
        "中国数字时代 网事纷呈": 0.9,
        "RBA Media releases": 1.1,
        "RBA Financial Stability Review": 1.1,
        "RBA Speeches": 1.0,
        "RBA Bulletin": 1.0,
    }
    file_override = read_source_quality("source_quality.yaml")
    if file_override:
        source_quality.update(file_override)
    source_quality_env = os.getenv("SOURCE_QUALITY_JSON", "").strip()
    if source_quality_env:
        try:
            override = json.loads(source_quality_env)
            if isinstance(override, dict):
                source_quality.update({str(k): float(v) for k, v in override.items()})
        except Exception as exc:
            log(f"Invalid SOURCE_QUALITY_JSON; using defaults. Error: {exc}")
    topic_boost = {
        "macro": 1.2,
        "policy": 1.2,
        "markets": 1.0,
        "banking": 1.2,
        "real_estate": 0.8,
        "tech": 0.6,
        "fintech": 0.8,
    }
    entity_boost = {
        "pboc": 1.5,
        "cbirc": 1.2,
        "csrc": 1.2,
        "cmb": 1.5,
        "icbc": 1.0,
        "ccb": 1.0,
        "boc": 1.0,
        "abc": 1.0,
    }
    tier_boost = {0: 2.5, 1: 1.5, 2: 0.4}

    def score_item(item: FeedItem) -> Tuple[float, Dict[str, float]]:
        score = 0.0
        title = item.title.lower()
        keyword_score = sum(1.5 for kw in hot_keywords if kw in title)
        source_score = source_boost.get(item.source, 0.0)
        topic_score = sum(topic_boost.get(t, 0.0) for t in item.topics)
        entity_score = sum(entity_boost.get(e, 0.0) for e in item.entities)
        tier_score = tier_boost.get(item.source_tier, 0.0)
        recency_score = 0.0
        score += keyword_score + source_score + topic_score + entity_score + tier_score
        if item.published_utc:
            age_hours = (datetime.now(timezone.utc) - item.published_utc).total_seconds() / 3600
            if age_hours <= 6:
                recency_score = 3.0
            elif age_hours <= 24:
                recency_score = 1.0
        score += recency_score
        quality_mult = source_quality.get(item.source, 1.0)
        total = score * quality_mult
        breakdown = {
            "keyword": round(keyword_score, 3),
            "source_boost": round(source_score, 3),
            "topic": round(topic_score, 3),
            "entity": round(entity_score, 3),
            "tier": round(tier_score, 3),
            "recency": round(recency_score, 3),
            "source_quality_mult": round(quality_mult, 3),
            "pre_mult_total": round(score, 3),
            "total_score": round(total, 3),
        }
        return total, breakdown

    def sort_key(item: FeedItem) -> Tuple[float, float]:
        score, _ = score_item(item)
        ts = item.published_utc.timestamp() if item.published_utc else 0.0
        return (-score, -ts)

    ranked = sorted(items, key=sort_key)
    for item in ranked:
        score, breakdown = score_item(item)
        item.score_total = score
        item.score_breakdown = breakdown
        item.story_hash = build_story_hash(item)
    return ranked


def select_items(items: List[FeedItem]) -> List[FeedItem]:
    max_items = int(os.getenv("MAX_ITEMS", "5"))
    per_source_cap = int(os.getenv("MAX_PER_SOURCE", "2"))
    per_topic_cap = int(os.getenv("MAX_PER_TOPIC", "3"))
    selected: List[FeedItem] = []
    by_source: Dict[str, int] = {}
    by_topic: Dict[str, int] = {}
    undated_used = 0
    for item in items:
        if len(selected) >= max_items:
            break
        if is_low_value(item):
            continue
        if item.published_utc is None and undated_used >= 1:
            continue
        source_count = by_source.get(item.source, 0)
        if source_count >= per_source_cap:
            continue
        topic_counts = [by_topic.get(t, 0) for t in item.topics] if item.topics else [0]
        if any(c >= per_topic_cap for c in topic_counts):
            continue
        selected.append(item)
        by_source[item.source] = source_count + 1
        for t in item.topics:
            by_topic[t] = by_topic.get(t, 0) + 1
        if item.published_utc is None:
            undated_used += 1
    return selected


def cluster_items(items: List[FeedItem]) -> List[FeedItem]:
    """Near-duplicate clustering; keep strongest representative story."""
    threshold = float(os.getenv("STORY_SIMILARITY_THRESHOLD", "90"))
    clustered = cluster_near_duplicates(items, similarity_threshold=threshold)
    out: List[FeedItem] = []
    for grouped in clustered:
        item = grouped.item
        if isinstance(item, FeedItem):
            item.story_hash = grouped.story_hash
            out.append(item)
    return out


def classify_items_for_relevance(client: OpenAI, items: List[FeedItem]) -> Tuple[List[FeedItem], List[FeedItem]]:
    """Run domain gate -> LLM classify -> consistency validate, and keep auditable results."""
    accepted: List[FeedItem] = []
    audited: List[FeedItem] = []
    llm_on_hard_pass = env_flag("LLM_ON_HARD_PASS", default=False)
    max_soft_llm_items = int(os.getenv("MAX_SOFT_LLM_ITEMS", "20"))
    soft_llm_used = 0
    llm_calls = 0
    for item in items:
        if len(audited) % 10 == 0 and audited:
            log(f"Classification progress: {len(audited)}/{len(items)} processed.")
        gate = domain_gate(item)
        item.gate_pass = gate.passed
        item.gate_mode = gate.gate
        item.gate_reject_reason = gate.reject_reason or ""
        gate_finance_hits = ",".join(gate.signals.get("finance_hits", []))
        gate_exclude_hits = ",".join(gate.signals.get("exclude_hits", []))

        if not gate.passed:
            item.llm_categories = []
            item.final_categories = []
            item.evidence_matched_phrases = []
            item.category_validation_notes = (
                f"gate={item.gate_mode};rejected_by_gate:{item.gate_reject_reason};"
                f"finance_hits=[{gate_finance_hits}];exclude_hits=[{gate_exclude_hits}]"
            )
            audited.append(item)
            continue

        if gate.gate == "hard_pass" and not llm_on_hard_pass:
            inferred = infer_categories_from_rules(item)
            item.llm_categories = inferred
            item.llm_confidence = 1.0
            item.evidence_matched_phrases = gate.signals.get("finance_hits", [])[:6]
            item.final_categories = inferred
            item.category_validation_notes = (
                f"gate={item.gate_mode};rule_based_hard_pass;"
                f"finance_hits=[{gate_finance_hits}];exclude_hits=[{gate_exclude_hits}]"
            )
            if inferred:
                item.category = map_to_section(inferred)
                item.topics = inferred[:]
                accepted.append(item)
            audited.append(item)
            continue

        if gate.gate == "soft" and soft_llm_used >= max_soft_llm_items:
            inferred = infer_categories_from_rules(item)
            item.llm_categories = inferred
            item.llm_confidence = 0.0
            item.evidence_matched_phrases = inferred[:6]
            item.final_categories = inferred
            item.category_validation_notes = (
                f"gate={item.gate_mode};skipped_llm_due_to_soft_budget_rule_fallback;"
                f"finance_hits=[{gate_finance_hits}];exclude_hits=[{gate_exclude_hits}]"
            )
            if inferred:
                item.category = map_to_section(inferred)
                item.topics = inferred[:]
                accepted.append(item)
            audited.append(item)
            continue

        if gate.gate == "soft":
            soft_llm_used += 1

        llm_calls += 1
        llm_result = classify_with_llm(client, item)
        validated = validate_category_consistency(item, llm_result)

        item.llm_categories = llm_result.categories
        item.llm_confidence = llm_result.confidence
        item.evidence_matched_phrases = llm_result.evidence_matched_phrases
        item.final_categories = validated.final_categories
        item.category_validation_notes = (
            f"gate={item.gate_mode};{validated.category_validation_notes};"
            f"finance_hits=[{gate_finance_hits}];exclude_hits=[{gate_exclude_hits}]"
        )
        item.category = map_to_section(validated.final_categories)
        item.topics = validated.final_categories[:]  # selection quotas now align with final categories

        audited.append(item)
        if validated.final_relevant and validated.final_categories:
            accepted.append(item)

    log(
        "Classification summary: "
        f"accepted={len(accepted)}, audited={len(audited)}, llm_calls={llm_calls}, "
        f"soft_llm_used={soft_llm_used}/{max_soft_llm_items}."
    )
    return accepted, audited


def apply_priority_assessment(items: List[FeedItem]) -> List[FeedItem]:
    """Attach explainable priority assessment and filter out domain-irrelevant items."""
    priority_items: List[FeedItem] = []
    for item in items:
        assessment: PriorityAssessment = assess_priority(item)
        item.priority_assessment_json = assessment.to_json()
        item.priority_tier = assessment.priority_tier
        item.priority_score = assessment.priority_score
        item.reason_codes = assessment.reason_codes
        item.must_include = assessment.must_include
        item.source_tier = assessment.source_tier
        item.category = section_from_priority(assessment, item)
        item.topics = [item.category]
        if assessment.domain_relevant:
            priority_items.append(item)
    return priority_items


def select_priority_items(items: List[FeedItem]) -> List[FeedItem]:
    """Priority selection policy with must-include and per-section caps."""
    max_items = int(os.getenv("MAX_ITEMS", "8"))
    per_section_cap = int(os.getenv("MAX_PER_SECTION", "2"))
    min_items = int(os.getenv("MIN_ITEMS", "5"))
    focus_regions = {
        r.strip().lower()
        for r in os.getenv("FOCUS_REGIONS", "china,australia").split(",")
        if r.strip()
    }
    focus_min_items = int(os.getenv("FOCUS_REGION_MIN_ITEMS", "3"))

    def is_focus_item(item: FeedItem) -> bool:
        cats = [c.lower() for c in (item.final_categories or [])]
        title = item.title.lower()
        summary = item.summary.lower()
        text = f"{title} {summary}"
        if "china" in focus_regions and ("china" in cats or "china" in title or "中国" in text):
            return True
        if "australia" in focus_regions and (
            "australia" in cats
            or "australia" in title
            or "australian" in text
            or "australia" in text
            or "澳大利亚" in text
            or "澳洲" in text
            or "rba" in text
            or "apra" in text
            or "asic" in text
        ):
            return True
        return False

    ordered = sorted(
        items,
        key=lambda i: (
            0 if is_focus_item(i) else 1,
            i.priority_tier,
            -i.priority_score,
            -(i.published_utc.timestamp() if i.published_utc else 0.0),
        ),
    )
    must_pool = [i for i in ordered if i.must_include and i.priority_tier <= 1]
    selected: List[FeedItem] = []
    section_counts: Dict[str, int] = {}

    def can_add(item: FeedItem) -> bool:
        if len(selected) >= max_items:
            return False
        if section_counts.get(item.category, 0) >= per_section_cap:
            return False
        return True

    if must_pool:
        first = must_pool[0]
        if can_add(first):
            selected.append(first)
            section_counts[first.category] = section_counts.get(first.category, 0) + 1

    for item in ordered:
        if item in selected:
            continue
        if not can_add(item):
            continue
        selected.append(item)
        section_counts[item.category] = section_counts.get(item.category, 0) + 1
        if len(selected) >= max_items:
            break

    # Ensure focus coverage (China/Australia) when enough candidates exist.
    selected_focus = [i for i in selected if is_focus_item(i)]
    focus_candidates = [i for i in ordered if is_focus_item(i) and i not in selected]
    if len(selected_focus) < focus_min_items and focus_candidates:
        needed = min(focus_min_items - len(selected_focus), len(focus_candidates))
        for cand in focus_candidates[:needed]:
            if len(selected) < max_items:
                selected.append(cand)
                continue
            # Replace the weakest non-focus item when list is full.
            non_focus = [i for i in selected if not is_focus_item(i)]
            if not non_focus:
                break
            victim = sorted(
                non_focus,
                key=lambda i: (
                    i.priority_tier,
                    -i.priority_score,
                    -(i.published_utc.timestamp() if i.published_utc else 0.0),
                ),
                reverse=True,
            )[0]
            idx = selected.index(victim)
            selected[idx] = cand

    # If selection is too sparse due section caps, backfill to minimum requested items.
    if len(selected) < min_items:
        for item in ordered:
            if item in selected:
                continue
            if len(selected) >= min(min_items, max_items):
                break
            selected.append(item)

    # Keep final order deterministic after replacements/backfill.
    selected = sorted(
        selected,
        key=lambda i: (
            0 if is_focus_item(i) else 1,
            i.priority_tier,
            -i.priority_score,
            -(i.published_utc.timestamp() if i.published_utc else 0.0),
        ),
    )[:max_items]

    return selected


def build_prompt(items: List[FeedItem], melbourne_date: str) -> str:
    """Prompt to turn items into a short WhatsApp bulletin."""
    lines = [
        "You are drafting a WhatsApp news bulletin.",
        "Use only the provided titles, summaries, dates, and URLs. Do not invent facts.",
        "Select the best items for a banking/markets audience.",
        "Output format:",
        "Title line: CMB Daily Brief — {date}",
        "Then 3-5 bullets. Each bullet must be:",
        "• {headline} ({source}) — {short summary}",
        "Then a newline with the link.",
        "Summaries must be 12-18 words, factual, and avoid vague phrasing.",
        "Keep each bullet line under 180 characters.",
        f"Use this date for the title line (Australia/Melbourne): {melbourne_date}.",
        "If a title is non-English, keep it as-is and summarize in English.",
        "",
        "Items:",
    ]
    for i, item in enumerate(items, start=1):
        date_str = item.published_utc.isoformat() if item.published_utc else "unknown"
        summary = item.summary[:240] if item.summary else "no summary"
        topics = ",".join(item.topics) if item.topics else "none"
        lines.append(
            f"{i}. {item.title} | {item.source} | {date_str} | topics:{topics} | summary:{summary} | {item.url}"
        )
    return "\n".join(lines)


def generate_bulletin(client: OpenAI, items: List[FeedItem], melbourne_date: str) -> str:
    """Create the English bulletin from ranked items."""
    prompt = build_prompt(items, melbourne_date)
    response = client.responses.create(
        model="gpt-4.1-mini",
        input=prompt,
    )
    return response.output_text.strip()


def bilingualize_bulletin(
    client: OpenAI,
    bulletin: str,
    zh_variant: str = "zh-Hans",
) -> str:
    """Add a translation line below each bullet, preserving URLs and layout."""
    prompt = (
        "You will transform a WhatsApp news bulletin into bilingual output.\n"
        f"Chinese variant: {zh_variant}.\n"
        "Rules:\n"
        "- Preserve the original title line, then add a translated title line below it.\n"
        "- For each bullet line that starts with '• ', keep the original line.\n"
        "- Immediately below it, add a translation line prefixed with 'CN: ' if the original is English,"
        " or 'EN: ' if the original is Chinese.\n"
        "- If a bullet line is mixed language, choose the translation direction that makes it more readable.\n"
        "- Keep URLs exactly as-is and in their original lines. Do NOT translate or move URLs.\n"
        "- Keep translation lines concise: English <= 18 words, Chinese <= 26 characters.\n"
        "- Keep all line breaks; only add translation lines where required.\n"
        "- Return only the bilingual bulletin.\n\n"
        "Bulletin:\n"
        f"{bulletin}"
    )
    response = client.responses.create(
        model="gpt-4.1-mini",
        input=prompt,
        timeout=45,
    )
    return response.output_text.strip()


def translate_bulletin_to_chinese(client: OpenAI, bulletin: str) -> str:
    """Translate the full bulletin to Simplified Chinese, preserving structure and URLs."""
    prompt = (
        "将下面这份市场简报完整翻译成专业、简洁的简体中文。\n"
        "规则：\n"
        "- 保留所有 URL 原样，不要改动链接。\n"
        "- 翻译所有标题、分区名、项目符号、'Why it matters'、页脚字段。\n"
        "- 输出必须是纯中文版本，不要保留英文原文，不要添加解释。\n"
        "- 保持原有换行和整体结构，适合直接发送到 WhatsApp。\n\n"
        f"简报：\n{bulletin}"
    )
    response = client.responses.create(
        model="gpt-4.1-mini",
        input=prompt,
        timeout=45,
    )
    return response.output_text.strip()


def split_messages(text: str, max_len: int = 1400) -> List[str]:
    """Split long WhatsApp payloads into message-sized chunks."""
    if len(text) <= max_len:
        return [text]
    lines = text.splitlines()
    messages: List[str] = []
    current: List[str] = []
    current_len = 0
    for line in lines:
        add_len = len(line) + (1 if current else 0)
        if current_len + add_len > max_len and current:
            messages.append("\n".join(current))
            current = [line]
            current_len = len(line)
        else:
            if current:
                current_len += 1
            current.append(line)
            current_len += len(line)
    if current:
        messages.append("\n".join(current))
    return messages


def extract_used_urls(text: str, candidates: List[str]) -> List[str]:
    """Keep only URLs that were part of the candidate set."""
    url_pattern = re.compile(r"https?://\S+")
    found_raw = url_pattern.findall(text)
    found = [u.rstrip(").,];") for u in found_raw]
    candidate_set = set(candidates)
    used = [u for u in found if u in candidate_set]
    return list(dict.fromkeys(used))


def extract_template_bullets(text: str, count: int = 5) -> List[str]:
    """Pull bullet lines for Twilio template usage."""
    bullets: List[str] = []
    for line in text.splitlines():
        if line.startswith("• "):
            bullets.append(line[2:].strip())
        if len(bullets) >= count:
            break
    while len(bullets) < count:
        bullets.append("No additional items.")
    return bullets


def build_template_preview(
    bulletin: str,
    max_chars: int = 1500,
    max_bullets: int = 3,
) -> str:
    """Build a short template-safe preview; full bulletin is sent on user reply."""
    lines = [ln.strip() for ln in bulletin.splitlines() if ln.strip()]
    if not lines:
        return "今日简报已生成。回复 1 获取完整内容。"

    title = lines[0]
    bullets: List[str] = []
    for line in lines:
        if line.startswith("• "):
            bullets.append(line)
        if len(bullets) >= max_bullets:
            break

    out: List[str] = [title, ""]
    if bullets:
        out.extend(bullets)
    else:
        out.append("今日重点已更新。")

    preview = "\n".join(out).strip()
    if len(preview) > max_chars:
        preview = preview[: max_chars - 1].rstrip() + "…"
    return preview


def extract_bullet_lines(text: str, limit: int = 8) -> List[str]:
    bullets: List[str] = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("• "):
            bullets.append(s)
        if len(bullets) >= limit:
            break
    return bullets


def build_preview_from_bullets(
    title: str,
    bullets: List[str],
    max_chars: int = 650,
    suffix: str = "",
) -> str:
    out: List[str] = [title, ""]
    if bullets:
        out.extend(bullets)
    else:
        out.append("今日重点已更新。")
    if suffix:
        out.append("")
        out.append(suffix)
    text = "\n".join(out).strip()
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    return text


def build_two_part_template_payloads(
    bulletin: str,
    first_bullets: int = 3,
    second_bullets: int = 2,
    max_chars_each: int = 650,
) -> List[Dict[str, str]]:
    lines = [ln.strip() for ln in bulletin.splitlines() if ln.strip()]
    title = lines[0] if lines else "CMB Melbourne – Internal Use Only"
    bullets = extract_bullet_lines(bulletin, limit=max(first_bullets + second_bullets, 8))
    first = bullets[:first_bullets]
    second = bullets[first_bullets : first_bullets + second_bullets]
    part1 = build_preview_from_bullets(title, first, max_chars=max_chars_each, suffix="继续查看下一条消息。")
    part2 = build_preview_from_bullets(title, second, max_chars=max_chars_each, suffix="")
    return [{"1": part1}, {"1": part2}]


def build_section_template_payloads(
    bulletin: str,
    max_chars_each: int = 900,
    max_bullets_per_section: int = 2,
) -> List[Dict[str, str]]:
    """Build one template payload per section using canonical section headers."""
    lines = [ln.rstrip() for ln in bulletin.splitlines()]
    non_empty = [ln.strip() for ln in lines if ln.strip()]
    if not non_empty:
        return [{"1": "今日简报已生成。回复 1 获取完整内容。"}]

    title = non_empty[0]
    section_headers = set(SECTION_ORDER)
    payloads: List[Dict[str, str]] = []

    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line not in section_headers:
            i += 1
            continue

        section_title = line
        i += 1
        section_lines: List[str] = []
        while i < len(lines):
            s = lines[i].strip()
            if s in section_headers or s.startswith("Overall Market Tone:") or s.startswith("Primary Watch:") or s.startswith("Generated at:"):
                break
            if s:
                section_lines.append(s)
            i += 1

        if not any(s.startswith("• ") for s in section_lines):
            continue

        # Keep original item format: bullet + Why it matters (+ extra lines), capped by count.
        section_items: List[List[str]] = []
        current_item: List[str] = []
        for ln in section_lines:
            if ln.startswith("• "):
                if current_item:
                    section_items.append(current_item)
                current_item = [ln]
            else:
                if current_item:
                    current_item.append(ln)
        if current_item:
            section_items.append(current_item)
        if not section_items:
            continue

        section_items = section_items[:max_bullets_per_section]
        flattened_items: List[str] = []
        for item_lines in section_items:
            flattened_items.extend(item_lines)

        text = "\n".join([title, "", section_title, *flattened_items]).strip()
        if len(text) > max_chars_each:
            text = text[: max_chars_each - 1].rstrip() + "…"
        payloads.append({"1": text})

    return payloads if payloads else [{"1": build_template_preview(bulletin, max_chars=max_chars_each)}]


def split_template_preview(preview: str, max_chars: int = 700, max_parts: int = 2) -> List[str]:
    """Split template preview into small chunks to avoid Twilio template body limits."""
    if len(preview) <= max_chars:
        return [preview]
    parts = split_messages(preview, max_len=max_chars)
    if len(parts) <= max_parts:
        return parts
    merged: List[str] = []
    step = max(1, len(parts) // max_parts)
    for idx in range(0, len(parts), step):
        chunk = "\n".join(parts[idx : idx + step]).strip()
        if chunk:
            merged.append(chunk)
        if len(merged) >= max_parts:
            break
    return merged or [preview[:max_chars]]


def build_template_payloads_for_bulletin(
    bulletin: str,
    template_mode: str,
    use_full_bulletin_template: bool,
    force_two_template_messages: bool,
    *,
    max_plain_equivalent_len: int = 1400,
) -> List[Dict[str, str]]:
    """Build template payloads from bulletin text."""
    renewal_line = "回复1续订"

    def append_renewal_line(payloads: List[Dict[str, str]]) -> List[Dict[str, str]]:
        if not payloads:
            return payloads
        last_text = str(payloads[-1].get("1", "")).rstrip()
        if renewal_line not in last_text:
            payloads[-1]["1"] = (last_text + "\n\n" + renewal_line).strip()
        return payloads

    if use_full_bulletin_template:
        return append_renewal_line([{"1": bulletin}])
    if template_mode == "plain":
        return append_renewal_line(
            [{"1": part} for part in split_by_sections(bulletin, max_len=max_plain_equivalent_len)]
        )
    if template_mode == "section":
        return append_renewal_line(
            build_section_template_payloads(
                bulletin,
                max_chars_each=int(os.getenv("MAX_TEMPLATE_SECTION_CHARS", "900")),
                max_bullets_per_section=int(os.getenv("MAX_PER_SECTION", "2")),
            )
        )
    if template_mode == "multi":
        bullets = extract_template_bullets(bulletin, count=6)
        return append_renewal_line([
            {
                "1": bullets[0],
                "2": bullets[1],
                "3": bullets[2],
                "4": bullets[3],
                "5": bullets[4],
                "6": bullets[5],
            }
        ])
    if force_two_template_messages:
        return append_renewal_line(
            build_two_part_template_payloads(
                bulletin,
                first_bullets=int(os.getenv("TEMPLATE_PART1_BULLETS", "3")),
                second_bullets=int(os.getenv("TEMPLATE_PART2_BULLETS", "2")),
                max_chars_each=int(os.getenv("MAX_TEMPLATE_PART_CHARS", "650")),
            )
        )
    preview = build_template_preview(
        bulletin,
        max_chars=int(os.getenv("MAX_TEMPLATE_CHARS", "1500")),
        max_bullets=int(os.getenv("TEMPLATE_PREVIEW_BULLETS", "3")),
    )
    preview_chunks = split_template_preview(
        preview,
        max_chars=int(os.getenv("MAX_TEMPLATE_PART_CHARS", "700")),
        max_parts=int(os.getenv("TEMPLATE_PREVIEW_PARTS", "2")),
    )
    return append_renewal_line([{"1": chunk} for chunk in preview_chunks])


def post_process_bulletin(text: str) -> str:
    """Enforce bullet/URL structure and max bullet length."""
    max_chars = int(os.getenv("MAX_BULLET_CHARS", "180"))
    max_bullets = int(os.getenv("MAX_BULLETS", "5"))
    lines = text.splitlines()
    out: List[str] = []
    i = 0
    bullet_count = 0
    while i < len(lines):
        line = lines[i]
        if i == 0 and line.strip():
            title = line.strip()
            if not (title.startswith("*") and title.endswith("*")):
                title = f"*{title}*"
            out.append(title)
            i += 1
            continue
        if line.startswith("• "):
            if bullet_count >= max_bullets:
                i += 1
                continue
            bullet = line
            translation = ""
            url = ""
            if i + 1 < len(lines) and (lines[i + 1].startswith("CN: ") or lines[i + 1].startswith("EN: ")):
                translation = lines[i + 1].strip()
                i += 1
            if i + 1 < len(lines) and lines[i + 1].startswith("http"):
                url = lines[i + 1].strip()
                i += 1
            if " — " in bullet:
                head, summary = bullet.split(" — ", 1)
                head = head.strip()
                summary = summary.strip()
                if not head.startswith("• *"):
                    head = head.replace("• ", "• *") + "*"
                bullet = f"{head} — {summary}"
            if len(bullet) > max_chars:
                if " — " in bullet:
                    head, summary = bullet.split(" — ", 1)
                    keep = max_chars - len(head) - 3
                    if keep > 10:
                        summary = summary[:keep].rstrip()
                        bullet = f"{head} — {summary}"
            out.append(bullet)
            if translation:
                out.append(translation)
            if url:
                out.append(url)
            out.append("")
            bullet_count += 1
            i += 1
            continue
        out.append(line)
        i += 1
    return "\n".join(out).strip()


def send_whatsapp_messages(
    twilio_client: TwilioClient,
    from_number: str,
    to_number: str,
    messages: List[str],
) -> None:
    """Send one or more WhatsApp messages via Twilio."""
    for idx, body in enumerate(messages, start=1):
        twilio_client.messages.create(from_=from_number, to=to_number, body=body)
        log(f"Sent message {idx}/{len(messages)}.")


def send_messages_to_recipients(
    twilio_client: TwilioClient,
    from_number: str,
    recipients: List[str],
    messages: List[str],
) -> None:
    for recipient in recipients:
        send_whatsapp_messages(twilio_client, from_number, recipient, messages)


def send_whatsapp_template(
    twilio_client: TwilioClient,
    from_number: str,
    to_number: str,
    template_sid: str,
    variables: Dict[str, str],
) -> None:
    """Send a WhatsApp template message (no URLs)."""
    payload = json.dumps(variables, ensure_ascii=False)
    log(f"Sending template {template_sid} with variables: {payload}")
    try:
        message = twilio_client.messages.create(
            from_=from_number,
            to=to_number,
            content_sid=template_sid,
            content_variables=payload,
        )
        log(f"Sent WhatsApp template message. SID: {message.sid}")
    except Exception as exc:
        log(f"Failed to send WhatsApp template message: {exc}")
        raise


def filter_items_by_categories(items: List[FeedItem], categories: List[str]) -> List[FeedItem]:
    if not categories:
        return items
    selected = set(categories)
    return [item for item in items if item.category in selected]


def filter_bulletin_by_categories(bulletin: str, categories: List[str]) -> str:
    """Keep only selected section blocks from an already-rendered bulletin."""
    if not categories:
        return bulletin
    allowed = set(categories)
    section_headers = set(SECTION_ORDER)
    footer_prefixes = (
        "Overall Market Tone:",
        "Primary Watch:",
        "Generated at:",
        "整体市场基调：",
        "主要关注点：",
        "生成时间：",
    )
    lines = bulletin.splitlines()
    out: List[str] = []
    i = 0

    while i < len(lines) and lines[i].strip() not in section_headers:
        out.append(lines[i])
        i += 1

    kept_any_section = False
    while i < len(lines):
        line = lines[i].strip()
        if line in section_headers:
            section_title = line
            section_block = [lines[i]]
            i += 1
            while i < len(lines):
                s = lines[i].strip()
                if s in section_headers or any(s.startswith(prefix) for prefix in footer_prefixes):
                    break
                section_block.append(lines[i])
                i += 1
            if section_title in allowed:
                kept_any_section = True
                out.extend(section_block)
                out.append("")
            continue
        if any(line.startswith(prefix) for prefix in footer_prefixes):
            out.append(lines[i])
        i += 1

    if categories and not kept_any_section:
        return ""
    return "\n".join(out).strip()


def send_latest_bulletin(to_number: Optional[str] = None) -> Tuple[bool, str]:
    """Send the most recently generated bulletin to a WhatsApp number."""
    load_dotenv()
    required_env = [
        "TWILIO_ACCOUNT_SID",
        "TWILIO_AUTH_TOKEN",
        "WHATSAPP_FROM",
    ]
    missing = [key for key in required_env if not os.getenv(key)]
    if missing:
        message = f"Missing environment variables: {', '.join(missing)}"
        log(message)
        return False, message

    storage_dir = resolve_storage_dir()
    bulletin, candidate_urls = load_latest_bulletin(storage_dir)
    if not bulletin:
        message = "No latest bulletin available."
        log(message)
        return False, message

    messages = append_trailing_line_to_messages(
        split_by_sections(bulletin, max_len=1400),
        trailing_line="回复1续订",
        max_len=1400,
    )
    log(f"Prepared {len(messages)} baseline message(s) for WhatsApp.")

    twilio_client = TwilioClient(
        os.environ["TWILIO_ACCOUNT_SID"], os.environ["TWILIO_AUTH_TOKEN"]
    )
    if to_number:
        recipients = normalize_contacts(parse_contact_recipients(to_number))
    else:
        recipients = load_contact_recipients()
    if not recipients:
        message = "Missing contacts and no recipient provided."
        log(message)
        return False, message

    send_messages_to_recipients(
        twilio_client,
        os.environ["WHATSAPP_FROM"],
        recipients,
        messages,
    )

    used_urls = extract_used_urls(bulletin, candidate_urls)
    if not used_urls:
        message = "Warning: No URLs detected in output. No URLs will be stored as sent."
        log(message)
        return True, message

    sent_urls = load_sent_urls(storage_dir)
    updated = sent_urls + used_urls
    save_sent_urls(storage_dir, updated)
    message = f"Stored {len(used_urls)} sent URLs."
    log(message)
    return True, message


def run_generate_job() -> Tuple[bool, str]:
    """Heavy job: fetch/classify/summarize and store latest bulletin."""
    load_dotenv()
    if not os.getenv("OPENAI_API_KEY"):
        message = "Missing environment variables: OPENAI_API_KEY"
        log(message)
        return False, message

    sources = read_sources("rss_sources.yaml")
    if not sources:
        message = "No RSS sources found in rss_sources.yaml."
        log(message)
        return True, message

    storage_dir = resolve_storage_dir()
    init_db(storage_dir)
    migrate_sent_urls(storage_dir)
    sent_urls = load_sent_urls(storage_dir)
    sent_story_hashes = set(load_sent_story_hashes(storage_dir))
    openai_client = OpenAI(api_key=os.environ["OPENAI_API_KEY"])

    log(f"Loaded {len(sources)} RSS sources.")
    items = [enrich_item(i) for i in fetch_items(sources)]
    log(f"Fetched {len(items)} items.")

    now_utc = datetime.now(timezone.utc)
    recent_items = filter_recent(items, now_utc)
    log(f"{len(recent_items)} items within 24 hours with valid timestamps.")

    recent_items = dedupe_items(recent_items)
    log(f"{len(recent_items)} items after dedupe.")

    recent_items = [i for i in recent_items if i.url not in set(sent_urls)]
    log(f"{len(recent_items)} items after removing sent URLs.")

    pre_llm_items = limit_candidate_pool(recent_items)
    log(
        f"{len(pre_llm_items)} items after candidate pool limits "
        f"(per_source={os.getenv('MAX_CANDIDATES_PER_SOURCE', '5')}, "
        f"global={os.getenv('MAX_CANDIDATES_TOTAL', '60')}, "
        f"require_keyword={env_flag('REQUIRE_CANDIDATE_KEYWORD', default=True)})."
    )

    classified_items, audited_items = classify_items_for_relevance(openai_client, pre_llm_items)
    log(f"{len(classified_items)} items passed domain+classification checks.")

    ranked = rank_items(classified_items)
    prioritized = apply_priority_assessment(ranked)
    log(f"{len(prioritized)} items passed priority domain relevance.")
    clustered = cluster_items(prioritized)
    log(f"{len(clustered)} items after near-duplicate clustering.")

    fresh_story_items = [i for i in clustered if i.story_hash not in sent_story_hashes]
    log(f"{len(fresh_story_items)} items after removing sent story hashes.")

    fresh_story_items = sorted(
        fresh_story_items,
        key=lambda i: (
            i.priority_tier,
            -i.priority_score,
            -(i.published_utc.timestamp() if i.published_utc else 0.0),
        ),
    )
    top_items = select_priority_items(fresh_story_items)
    if not top_items and fresh_story_items:
        top_items = fresh_story_items[:8]
    store_articles(storage_dir, audited_items + fresh_story_items)
    log(f"Selected {len(top_items)} items for bulletin.")

    if not top_items:
        message = "No new items to generate."
        log(message)
        return True, message

    melbourne_tz = ZoneInfo("Australia/Melbourne")
    now_melbourne = datetime.now(melbourne_tz)
    melbourne_date = now_melbourne.strftime("%Y-%m-%d")
    generated_at = now_melbourne.strftime("%Y-%m-%d %H:%M:%S %Z")

    output_language = os.getenv("OUTPUT_LANGUAGE", "").strip().lower()
    chinese_only = output_language in {"zh", "zh-cn", "chinese"} or env_flag("CHINESE_ONLY", default=False)
    brief_mode = env_flag("BRIEF_MODE", default=True)
    bilingual_enabled = env_flag("BRIEF_BILINGUAL", default=False) or env_flag("BILINGUAL_MANDARIN", default=False)
    if chinese_only:
        bilingual_enabled = False
    if brief_mode:
        for item in top_items:
            summary = summarise_item(
                openai_client,
                title=item.title,
                snippet=item.summary,
                category=item.category,
                bilingual=bilingual_enabled,
            )
            item.one_liner = summary["one_liner"]
            item.why_matters = summary["why_matters"]
            item.one_liner_cn = summary.get("one_liner_cn", "")
        bulletin = render_brief(
            top_items,
            melbourne_date=melbourne_date,
            generated_at=generated_at,
            bilingual=bilingual_enabled,
        )
    else:
        bulletin_en = generate_bulletin(openai_client, top_items, melbourne_date)
        bulletin_en = post_process_bulletin(bulletin_en)
        legacy_bilingual = env_flag("LEGACY_BILINGUAL", default=True) or bilingual_enabled
        try:
            if legacy_bilingual:
                bulletin = bilingualize_bulletin(openai_client, bulletin_en, zh_variant="zh-Hans")
            else:
                bulletin = bulletin_en
        except Exception as exc:
            log(f"Warning: bilingualization failed, sending English only. Error: {exc}")
            bulletin = bulletin_en
        bulletin = post_process_bulletin(bulletin)
    if chinese_only:
        try:
            bulletin = translate_bulletin_to_chinese(openai_client, bulletin)
        except Exception as exc:
            log(f"Warning: Chinese-only translation failed, sending original bulletin. Error: {exc}")

    candidate_urls = [i.url for i in top_items]
    story_hashes = [i.story_hash for i in top_items if i.story_hash]
    save_latest_bulletin(
        storage_dir,
        bulletin,
        candidate_urls,
        story_hashes=story_hashes,
    )
    message = f"Generated latest bulletin with {len(top_items)} item(s)."
    log(message)
    return True, message


def run_job() -> Tuple[bool, str]:
    """Single-pass job: generate fresh bulletin first, then send to due contacts."""
    load_dotenv()
    required_send_env = [
        "TWILIO_ACCOUNT_SID",
        "TWILIO_AUTH_TOKEN",
        "WHATSAPP_FROM",
    ]
    missing_send = [key for key in required_send_env if not os.getenv(key)]
    if missing_send:
        message = f"Missing environment variables: {', '.join(missing_send)}"
        log(message)
        return False, message

    contact_profiles = load_contact_profiles()
    if not contact_profiles:
        message = "Missing contacts. Configure via /contacts or WHATSAPP_TO."
        log(message)
        return False, message
    due_profiles = [p for p in contact_profiles if contact_due_now(p)]
    if not due_profiles:
        message = "No contacts due at this time."
        log(message)
        return True, message

    gen_ok, gen_message = run_generate_job()
    if not gen_ok:
        return False, f"Generate failed: {gen_message}"
    if gen_message == "No new items to generate.":
        return True, "No new items to send."

    storage_dir = resolve_storage_dir()
    init_db(storage_dir)
    migrate_sent_urls(storage_dir)
    bulletin, candidate_urls = load_latest_bulletin(storage_dir)
    if not bulletin:
        message = "No latest bulletin available. Run /generate first."
        log(message)
        return False, message
    latest_story_hashes = load_latest_story_hashes(storage_dir)

    twilio_client = TwilioClient(
        os.environ["TWILIO_ACCOUNT_SID"], os.environ["TWILIO_AUTH_TOKEN"]
    )
    recipient_category_map = {
        str(p["number"]): [str(c) for c in p.get("categories", [])]
        for p in due_profiles
    }
    recipients = [str(p["number"]) for p in due_profiles]

    template_sid = os.getenv("WHATSAPP_TEMPLATE_SID", "").strip()
    use_full_bulletin_template = env_flag("WHATSAPP_TEMPLATE_USE_FULL_BULLETIN", default=True)
    template_mode = os.getenv("WHATSAPP_TEMPLATE_MODE", "single").strip().lower()
    force_two_template_messages = env_flag("TEMPLATE_FORCE_TWO_PARTS", default=True)

    sent_recipients = 0
    all_used_urls: List[str] = []
    for recipient in recipients:
        categories = recipient_category_map.get(recipient, [])
        recipient_bulletin = filter_bulletin_by_categories(bulletin, categories)
        if not recipient_bulletin:
            log(f"Skip {recipient}: no items in selected categories.")
            continue

        all_used_urls.extend(extract_used_urls(recipient_bulletin, candidate_urls))
        if template_sid:
            payloads_for_recipient = build_template_payloads_for_bulletin(
                recipient_bulletin,
                template_mode=template_mode,
                use_full_bulletin_template=use_full_bulletin_template,
                force_two_template_messages=force_two_template_messages,
            )
            for payload in payloads_for_recipient:
                send_whatsapp_template(
                    twilio_client,
                    os.environ["WHATSAPP_FROM"],
                    recipient,
                    template_sid,
                    payload,
                )
        else:
            recipient_messages = append_trailing_line_to_messages(
                split_by_sections(recipient_bulletin, max_len=1400),
                trailing_line="回复1续订",
                max_len=1400,
            )
            send_whatsapp_messages(
                twilio_client, os.environ["WHATSAPP_FROM"], recipient, recipient_messages
            )
        mark_contact_sent_now(recipient)
        sent_recipients += 1

    if sent_recipients == 0:
        message = "No due recipients had matching categories."
        log(message)
        return True, message

    if all_used_urls:
        save_sent_urls(storage_dir, all_used_urls)
    if latest_story_hashes:
        save_sent_story_hashes(storage_dir, latest_story_hashes)

    message = f"Sent latest bulletin to {sent_recipients} due recipient(s)."
    log(message)
    return True, message


def main() -> None:
    ok, _ = run_job()
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()

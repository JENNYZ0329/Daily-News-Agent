from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List
from zoneinfo import ZoneInfo

from brief import SECTION_ORDER
from dotenv import load_dotenv

try:
    from google.cloud import firestore
except Exception:
    firestore = None


load_dotenv()

ENV_PATH = Path(__file__).resolve().parent / ".env"
DEFAULT_SEND_TIME = "09:00"
DEFAULT_TIMEZONE = "Australia/Melbourne"
CONTACT_PROFILES_ENV_KEY = "CONTACT_PROFILES_JSON"
GLOBAL_SEND_TIME_ENV_KEY = "GLOBAL_SEND_TIME"
GLOBAL_TIMEZONE_ENV_KEY = "GLOBAL_TIMEZONE"


def available_categories() -> List[str]:
    return list(SECTION_ORDER)


def _normalize_send_time(value: object) -> str:
    raw = str(value or "").strip()
    if not re.fullmatch(r"\d{2}:\d{2}", raw):
        return DEFAULT_SEND_TIME
    hh = int(raw[:2])
    mm = int(raw[3:])
    if hh < 0 or hh > 23 or mm < 0 or mm > 59:
        return DEFAULT_SEND_TIME
    return f"{hh:02d}:{mm:02d}"


def _normalize_timezone(value: object) -> str:
    raw = str(value or "").strip()
    if not raw:
        return DEFAULT_TIMEZONE
    try:
        ZoneInfo(raw)
        return raw
    except Exception:
        return DEFAULT_TIMEZONE


def _effective_schedule(profile: Dict[str, object]) -> tuple[str, str]:
    """Return the active schedule for a profile.

    If per-contact schedule is disabled, fall back to global defaults.
    """
    if bool(profile.get("schedule_enabled", False)):
        return (
            _normalize_send_time(profile.get("send_time", DEFAULT_SEND_TIME)),
            _normalize_timezone(profile.get("timezone", DEFAULT_TIMEZONE)),
        )
    return (
        _normalize_send_time(os.getenv(GLOBAL_SEND_TIME_ENV_KEY, DEFAULT_SEND_TIME)),
        _normalize_timezone(os.getenv(GLOBAL_TIMEZONE_ENV_KEY, DEFAULT_TIMEZONE)),
    )


def parse_recipients(raw: str) -> List[str]:
    return [r.strip() for r in re.split(r"[,\n;]+", raw or "") if r.strip()]


def normalize_contacts(contacts: List[str]) -> List[str]:
    seen = set()
    normalized: List[str] = []
    for contact in contacts:
        value = contact.strip()
        if not value:
            continue
        if value.startswith("+"):
            value = f"whatsapp:{value}"
        if value.lower().startswith("whatsapp:"):
            suffix = value[len("whatsapp:") :]
            value = f"whatsapp:{suffix}"
        if value not in seen:
            seen.add(value)
            normalized.append(value)
    return normalized


def _get_backend_mode() -> str:
    mode = os.getenv("CONTACTS_BACKEND", "auto").strip().lower()
    if mode in {"firestore", "env", "auto"}:
        return mode
    return "auto"


def _should_use_firestore() -> bool:
    mode = _get_backend_mode()
    if mode == "env":
        return False
    if mode == "firestore":
        return True
    return bool(os.getenv("K_SERVICE") or os.getenv("GOOGLE_CLOUD_PROJECT"))


def _firestore_project() -> str:
    return (
        os.getenv("GOOGLE_CLOUD_PROJECT")
        or os.getenv("GCP_PROJECT")
        or os.getenv("GCLOUD_PROJECT")
        or ""
    ).strip()


def _firestore_doc_path() -> tuple[str, str]:
    collection = os.getenv("CONTACTS_COLLECTION", "agent_contacts").strip() or "agent_contacts"
    doc_id = os.getenv("CONTACTS_DOC_ID", "whatsapp").strip() or "whatsapp"
    return collection, doc_id


def _get_firestore_client():
    if firestore is None:
        raise RuntimeError("google-cloud-firestore is not installed.")
    project = _firestore_project()
    if not project:
        raise RuntimeError("Missing GOOGLE_CLOUD_PROJECT for Firestore backend.")
    return firestore.Client(project=project)


def _normalize_profile(raw: object) -> Dict[str, List[str] | str] | None:
    if not isinstance(raw, dict):
        return None
    number = str(raw.get("number", "")).strip()
    normalized_numbers = normalize_contacts([number])
    if not normalized_numbers:
        return None
    number = normalized_numbers[0]
    name = str(raw.get("name", "")).strip()
    raw_categories = raw.get("categories", [])
    if not isinstance(raw_categories, list):
        raw_categories = []
    allowed = set(available_categories())
    categories = [str(c) for c in raw_categories if str(c) in allowed]
    # stable order for rendering and matching
    categories = [c for c in available_categories() if c in set(categories)]
    schedule_enabled_raw = str(raw.get("schedule_enabled", "0")).strip().lower()
    schedule_enabled = schedule_enabled_raw in {"1", "true", "yes", "on"}
    send_time = _normalize_send_time(raw.get("send_time", DEFAULT_SEND_TIME))
    tz_name = _normalize_timezone(raw.get("timezone", DEFAULT_TIMEZONE))
    last_sent_local_date = str(raw.get("last_sent_local_date", "")).strip()
    if last_sent_local_date and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", last_sent_local_date):
        last_sent_local_date = ""
    return {
        "name": name,
        "number": number,
        "categories": categories,
        "schedule_enabled": schedule_enabled,
        "send_time": send_time,
        "timezone": tz_name,
        "last_sent_local_date": last_sent_local_date,
    }


def _dedupe_profiles(profiles: List[Dict[str, List[str] | str]]) -> List[Dict[str, List[str] | str]]:
    merged: Dict[str, Dict[str, object]] = {}
    for profile in profiles:
        number = str(profile["number"])
        name = str(profile.get("name", "")).strip()
        categories = set(str(c) for c in profile.get("categories", []) if str(c))
        if number not in merged:
            merged[number] = {
                "name": name,
                "categories": set(),
                "schedule_enabled": bool(profile.get("schedule_enabled", False)),
                "send_time": _normalize_send_time(profile.get("send_time", DEFAULT_SEND_TIME)),
                "timezone": _normalize_timezone(profile.get("timezone", DEFAULT_TIMEZONE)),
                "last_sent_local_date": str(profile.get("last_sent_local_date", "")).strip(),
            }
        if name:
            merged[number]["name"] = name
        merged[number]["categories"] = set(merged[number]["categories"]) | categories
        # Prefer explicit schedule settings if provided later.
        merged[number]["schedule_enabled"] = bool(profile.get("schedule_enabled", merged[number]["schedule_enabled"]))
        merged[number]["send_time"] = _normalize_send_time(profile.get("send_time", merged[number]["send_time"]))
        merged[number]["timezone"] = _normalize_timezone(profile.get("timezone", merged[number]["timezone"]))
        latest_date = str(profile.get("last_sent_local_date", "")).strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", latest_date):
            merged[number]["last_sent_local_date"] = latest_date
    out: List[Dict[str, List[str] | str]] = []
    for number in normalize_contacts(list(merged.keys())):
        profile = merged.get(number, {})
        cats = [c for c in available_categories() if c in set(profile.get("categories", set()))]
        out.append(
            {
                "name": str(profile.get("name", "")).strip(),
                "number": number,
                "categories": cats,
                "schedule_enabled": bool(profile.get("schedule_enabled", False)),
                "send_time": _normalize_send_time(profile.get("send_time", DEFAULT_SEND_TIME)),
                "timezone": _normalize_timezone(profile.get("timezone", DEFAULT_TIMEZONE)),
                "last_sent_local_date": str(profile.get("last_sent_local_date", "")).strip(),
            }
        )
    return out


def _profiles_from_recipients(recipients: List[str]) -> List[Dict[str, List[str] | str]]:
    return [
        {
            "name": "",
            "number": n,
            "categories": [],
            "schedule_enabled": False,
            "send_time": DEFAULT_SEND_TIME,
            "timezone": DEFAULT_TIMEZONE,
            "last_sent_local_date": "",
        }
        for n in normalize_contacts(recipients)
    ]


def _read_firestore_profiles() -> List[Dict[str, List[str] | str]]:
    client = _get_firestore_client()
    collection, doc_id = _firestore_doc_path()
    snapshot = client.collection(collection).document(doc_id).get()
    if not snapshot.exists:
        return []
    data = snapshot.to_dict() or {}
    raw_profiles = data.get("profiles", [])
    if isinstance(raw_profiles, list) and raw_profiles:
        normalized_profiles: List[Dict[str, List[str] | str]] = []
        for raw in raw_profiles:
            profile = _normalize_profile(raw)
            if profile:
                normalized_profiles.append(profile)
        if normalized_profiles:
            return _dedupe_profiles(normalized_profiles)
    recipients = data.get("recipients", [])
    if isinstance(recipients, list):
        return _profiles_from_recipients([str(x) for x in recipients])
    return []


def _write_firestore_profiles(profiles: List[Dict[str, List[str] | str]]) -> None:
    client = _get_firestore_client()
    collection, doc_id = _firestore_doc_path()
    normalized_profiles = _dedupe_profiles(profiles)
    recipients = [str(p["number"]) for p in normalized_profiles]
    client.collection(collection).document(doc_id).set(
        {
            "recipients": recipients,
            "profiles": normalized_profiles,
            "updated_at_unix": int(time.time()),
        }
    )


def _read_env_profiles() -> List[Dict[str, List[str] | str]]:
    raw_profiles = os.environ.get(CONTACT_PROFILES_ENV_KEY, "").strip()
    if raw_profiles:
        try:
            decoded = json.loads(raw_profiles)
            if isinstance(decoded, list):
                parsed_profiles: List[Dict[str, List[str] | str]] = []
                for raw in decoded:
                    profile = _normalize_profile(raw)
                    if profile:
                        parsed_profiles.append(profile)
                if parsed_profiles:
                    return _dedupe_profiles(parsed_profiles)
        except Exception:
            pass
    raw = os.environ.get("WHATSAPP_TO", "")
    recipients = normalize_contacts(parse_recipients(raw))
    return _profiles_from_recipients(recipients)


def _write_env_var(key: str, value: str) -> None:
    lines: List[str] = []
    if ENV_PATH.exists():
        lines = ENV_PATH.read_text(encoding="utf-8").splitlines()

    new_line = f"{key}={value}"
    replaced = False
    output: List[str] = []
    for line in lines:
        if line.startswith(f"{key}="):
            if not replaced:
                output.append(new_line)
                replaced = True
            continue
        output.append(line)
    if not replaced:
        output.append(new_line)

    ENV_PATH.write_text("\n".join(output).rstrip() + "\n", encoding="utf-8")
    os.environ[key] = value


def _write_env_profiles(profiles: List[Dict[str, List[str] | str]]) -> None:
    deduped_profiles = _dedupe_profiles(profiles)
    normalized = [str(p["number"]) for p in deduped_profiles]
    _write_env_var("WHATSAPP_TO", ",".join(normalized))
    _write_env_var(
        CONTACT_PROFILES_ENV_KEY,
        json.dumps(deduped_profiles, separators=(",", ":"), ensure_ascii=True),
    )


def list_contact_profiles() -> List[Dict[str, List[str] | str]]:
    if _should_use_firestore():
        try:
            return _read_firestore_profiles()
        except Exception as exc:
            if _get_backend_mode() == "firestore":
                raise RuntimeError(f"Firestore read failed: {exc}") from exc
    return _read_env_profiles()


def list_contacts() -> List[str]:
    return [str(p["number"]) for p in list_contact_profiles()]


def add_contact(contact: str, name: str = "") -> List[str]:
    normalized_one = normalize_contacts([contact])
    if not normalized_one:
        raise ValueError("Invalid contact.")

    profiles = list_contact_profiles()
    numbers = [str(p["number"]) for p in profiles]
    updated_numbers = normalize_contacts(numbers + normalized_one)
    normalized_name = str(name or "").strip()
    updated_profiles: List[Dict[str, List[str] | str]] = []
    by_number = {str(p["number"]): p for p in profiles}
    for number in updated_numbers:
        existing = by_number.get(number, {"number": number, "categories": []})
        existing_name = str(existing.get("name", "")).strip()
        final_name = normalized_name if number == normalized_one[0] and normalized_name else existing_name
        updated_profiles.append(
            {
                "name": final_name,
                "number": number,
                "categories": [str(c) for c in existing.get("categories", []) if str(c) in set(available_categories())],
                "schedule_enabled": bool(existing.get("schedule_enabled", False)),
                "send_time": _normalize_send_time(existing.get("send_time", DEFAULT_SEND_TIME)),
                "timezone": _normalize_timezone(existing.get("timezone", DEFAULT_TIMEZONE)),
                "last_sent_local_date": str(existing.get("last_sent_local_date", "")).strip(),
            }
        )
    if _should_use_firestore():
        try:
            _write_firestore_profiles(updated_profiles)
            return [str(p["number"]) for p in updated_profiles]
        except Exception as exc:
            if _get_backend_mode() == "firestore":
                raise RuntimeError(f"Firestore write failed: {exc}") from exc
    _write_env_profiles(updated_profiles)
    return [str(p["number"]) for p in updated_profiles]


def remove_contact(contact: str) -> List[str]:
    normalized_one = normalize_contacts([contact])
    if not normalized_one:
        raise ValueError("Invalid contact.")
    target = normalized_one[0]

    profiles = list_contact_profiles()
    updated_profiles = [p for p in profiles if str(p["number"]) != target]
    if _should_use_firestore():
        try:
            _write_firestore_profiles(updated_profiles)
            return [str(p["number"]) for p in updated_profiles]
        except Exception as exc:
            if _get_backend_mode() == "firestore":
                raise RuntimeError(f"Firestore write failed: {exc}") from exc
    _write_env_profiles(updated_profiles)
    return [str(p["number"]) for p in updated_profiles]


def set_contact_categories(contact: str, categories: List[str]) -> List[Dict[str, List[str] | str]]:
    normalized_one = normalize_contacts([contact])
    if not normalized_one:
        raise ValueError("Invalid contact.")
    target = normalized_one[0]
    allowed = set(available_categories())
    sanitized = [str(c) for c in categories if str(c) in allowed]
    sanitized = [c for c in available_categories() if c in set(sanitized)]

    profiles = list_contact_profiles()
    found = False
    updated_profiles: List[Dict[str, List[str] | str]] = []
    for profile in profiles:
        number = str(profile["number"])
        if number == target:
            updated_profiles.append(
                {
                    "name": str(profile.get("name", "")).strip(),
                    "number": number,
                    "categories": sanitized,
                    "schedule_enabled": bool(profile.get("schedule_enabled", False)),
                    "send_time": _normalize_send_time(profile.get("send_time", DEFAULT_SEND_TIME)),
                    "timezone": _normalize_timezone(profile.get("timezone", DEFAULT_TIMEZONE)),
                    "last_sent_local_date": str(profile.get("last_sent_local_date", "")).strip(),
                }
            )
            found = True
        else:
            updated_profiles.append(
                {
                    "name": str(profile.get("name", "")).strip(),
                    "number": number,
                    "categories": [str(c) for c in profile.get("categories", []) if str(c) in allowed],
                    "schedule_enabled": bool(profile.get("schedule_enabled", False)),
                    "send_time": _normalize_send_time(profile.get("send_time", DEFAULT_SEND_TIME)),
                    "timezone": _normalize_timezone(profile.get("timezone", DEFAULT_TIMEZONE)),
                    "last_sent_local_date": str(profile.get("last_sent_local_date", "")).strip(),
                }
            )
    if not found:
        updated_profiles.append(
            {
                "name": "",
                "number": target,
                "categories": sanitized,
                "schedule_enabled": False,
                "send_time": DEFAULT_SEND_TIME,
                "timezone": DEFAULT_TIMEZONE,
                "last_sent_local_date": "",
            }
        )

    if _should_use_firestore():
        try:
            _write_firestore_profiles(updated_profiles)
            return _dedupe_profiles(updated_profiles)
        except Exception as exc:
            if _get_backend_mode() == "firestore":
                raise RuntimeError(f"Firestore write failed: {exc}") from exc
    _write_env_profiles(updated_profiles)
    return _dedupe_profiles(updated_profiles)


def contact_category_map() -> Dict[str, List[str]]:
    return {
        str(profile["number"]): [str(c) for c in profile.get("categories", [])]
        for profile in list_contact_profiles()
    }


def set_contact_schedule(
    contact: str,
    schedule_enabled: bool,
    send_time: str,
    timezone_name: str,
) -> List[Dict[str, List[str] | str]]:
    normalized_one = normalize_contacts([contact])
    if not normalized_one:
        raise ValueError("Invalid contact.")
    target = normalized_one[0]
    normalized_time = _normalize_send_time(send_time)
    normalized_tz = _normalize_timezone(timezone_name)

    profiles = list_contact_profiles()
    found = False
    updated_profiles: List[Dict[str, List[str] | str]] = []
    for profile in profiles:
        number = str(profile["number"])
        if number == target:
            updated_profiles.append(
                {
                    "number": number,
                    "name": str(profile.get("name", "")).strip(),
                    "categories": [str(c) for c in profile.get("categories", []) if str(c) in set(available_categories())],
                    "schedule_enabled": bool(schedule_enabled),
                    "send_time": normalized_time,
                    "timezone": normalized_tz,
                    "last_sent_local_date": str(profile.get("last_sent_local_date", "")).strip(),
                }
            )
            found = True
        else:
            updated_profiles.append(profile)
    if not found:
        updated_profiles.append(
            {
                "number": target,
                "name": "",
                "categories": [],
                "schedule_enabled": bool(schedule_enabled),
                "send_time": normalized_time,
                "timezone": normalized_tz,
                "last_sent_local_date": "",
            }
        )

    if _should_use_firestore():
        try:
            _write_firestore_profiles(updated_profiles)
            return _dedupe_profiles(updated_profiles)
        except Exception as exc:
            if _get_backend_mode() == "firestore":
                raise RuntimeError(f"Firestore write failed: {exc}") from exc
    _write_env_profiles(updated_profiles)
    return _dedupe_profiles(updated_profiles)


def contact_due_now(profile: Dict[str, object], now_utc: datetime | None = None) -> bool:
    send_time, tz_name = _effective_schedule(profile)
    hh = int(send_time[:2])
    mm = int(send_time[3:])
    grace_minutes = int(os.getenv("CONTACT_SEND_GRACE_MINUTES", "15"))
    now = now_utc or datetime.now(timezone.utc)
    local_now = now.astimezone(ZoneInfo(tz_name))
    scheduled_minute = hh * 60 + mm
    current_minute = local_now.hour * 60 + local_now.minute
    if current_minute < scheduled_minute:
        return False
    if current_minute - scheduled_minute > max(0, grace_minutes):
        return False
    local_date = local_now.strftime("%Y-%m-%d")
    return str(profile.get("last_sent_local_date", "")).strip() != local_date


def mark_contact_sent_now(contact: str, now_utc: datetime | None = None) -> None:
    normalized_one = normalize_contacts([contact])
    if not normalized_one:
        return
    target = normalized_one[0]
    now = now_utc or datetime.now(timezone.utc)
    profiles = list_contact_profiles()
    updated_profiles: List[Dict[str, List[str] | str]] = []
    changed = False
    for profile in profiles:
        number = str(profile.get("number", "")).strip()
        if number != target:
            updated_profiles.append(profile)
            continue
        _, tz_name = _effective_schedule(profile)
        local_date = now.astimezone(ZoneInfo(tz_name)).strftime("%Y-%m-%d")
        updated = dict(profile)
        updated["last_sent_local_date"] = local_date
        updated_profiles.append(updated)
        changed = True
    if not changed:
        return
    if _should_use_firestore():
        try:
            _write_firestore_profiles(updated_profiles)
            return
        except Exception:
            if _get_backend_mode() == "firestore":
                raise
    _write_env_profiles(updated_profiles)

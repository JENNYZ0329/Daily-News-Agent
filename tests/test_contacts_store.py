from __future__ import annotations

import json
from pathlib import Path

import contacts_store


def _set_env(monkeypatch):
    monkeypatch.setenv("CONTACTS_BACKEND", "env")
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)


def test_env_backend_persists_full_profiles(monkeypatch, tmp_path):
    _set_env(monkeypatch)
    env_path = Path(tmp_path) / ".env"
    monkeypatch.setattr(contacts_store, "ENV_PATH", env_path)
    monkeypatch.setenv("WHATSAPP_TO", "whatsapp:+10000000001")
    monkeypatch.delenv(contacts_store.CONTACT_PROFILES_ENV_KEY, raising=False)

    contacts_store.set_contact_schedule(
        "whatsapp:+10000000001",
        schedule_enabled=True,
        send_time="08:30",
        timezone_name="Australia/Sydney",
    )

    stored = env_path.read_text(encoding="utf-8")
    assert "CONTACT_PROFILES_JSON=" in stored
    raw_json = str(contacts_store.os.environ.get(contacts_store.CONTACT_PROFILES_ENV_KEY, ""))
    decoded = json.loads(raw_json)
    assert isinstance(decoded, list)
    assert decoded[0]["schedule_enabled"] is True
    assert decoded[0]["send_time"] == "08:30"
    assert decoded[0]["timezone"] == "Australia/Sydney"


def test_env_backend_reads_profiles_json_with_schedule(monkeypatch):
    _set_env(monkeypatch)
    profiles = [
        {
            "name": "",
            "number": "whatsapp:+10000000001",
            "categories": [],
            "schedule_enabled": True,
            "send_time": "10:05",
            "timezone": "Australia/Melbourne",
            "last_sent_local_date": "2026-02-23",
        }
    ]
    monkeypatch.setenv(contacts_store.CONTACT_PROFILES_ENV_KEY, json.dumps(profiles))
    monkeypatch.setenv("WHATSAPP_TO", "whatsapp:+10000000001")

    loaded = contacts_store.list_contact_profiles()

    assert len(loaded) == 1
    assert loaded[0]["schedule_enabled"] is True
    assert loaded[0]["send_time"] == "10:05"
    assert loaded[0]["last_sent_local_date"] == "2026-02-23"

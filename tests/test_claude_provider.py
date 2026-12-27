"""Tests for ClaudeProvider's rate-limit handling (payload cache, 429 fallback)."""

from __future__ import annotations

import json
import time

import pytest

from ai_usage_indicator.net import HttpError
from ai_usage_indicator.providers import claude as claude_mod
from ai_usage_indicator.providers.base import ProviderError
from ai_usage_indicator.providers.claude import ClaudeProvider
from ai_usage_indicator.telemetry import Confidence, Source

PAYLOAD = {
    "five_hour": {"utilization": 12.0, "resets_at": "2099-01-01T00:00:00+00:00"},
    "seven_day": {"utilization": 13.0, "resets_at": "2099-01-03T00:00:00+00:00"},
}


@pytest.fixture
def provider(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    creds = tmp_path / "credentials.json"
    creds.write_text(
        json.dumps(
            {"claudeAiOauth": {"accessToken": "tok", "expiresAt": (time.time() + 3600) * 1000}}
        )
    )
    return ClaudeProvider("claude", {"credentials_path": str(creds)})


def _age_cache(provider, seconds):
    cached = json.loads(provider._cache_path.read_text())
    cached["fetched_at"] -= seconds
    provider._cache_path.write_text(json.dumps(cached))


def _rate_limited(url, headers):
    raise HttpError(429, "rate limited")


def test_recent_payload_is_reused_without_a_second_call(provider, monkeypatch):
    calls = []
    monkeypatch.setattr(claude_mod, "get_json", lambda u, h: calls.append(u) or PAYLOAD)

    first = provider.fetch_telemetry()
    second = provider.fetch_telemetry()

    assert len(calls) == 1
    assert first.source is Source.OAUTH_API
    assert second.source is Source.CACHE
    assert second.confidence is Confidence.AUTHORITATIVE
    assert [w.id for w in second.windows] == [w.id for w in first.windows]


def test_429_replays_last_good_payload_as_stale(provider, monkeypatch):
    monkeypatch.setattr(claude_mod, "get_json", lambda u, h: PAYLOAD)
    provider.fetch_telemetry()
    _age_cache(provider, claude_mod.MIN_FETCH_GAP_SECONDS + 5)

    monkeypatch.setattr(claude_mod, "get_json", _rate_limited)
    telemetry = provider.fetch_telemetry()

    assert telemetry.source is Source.CACHE
    assert telemetry.confidence is Confidence.STALE
    assert provider.safe_fetch().error is None


def test_429_without_usable_cache_is_a_clear_error(provider, monkeypatch):
    monkeypatch.setattr(claude_mod, "get_json", _rate_limited)
    with pytest.raises(ProviderError, match="rate limited"):
        provider.fetch_telemetry()

    monkeypatch.setattr(claude_mod, "get_json", lambda u, h: PAYLOAD)
    provider.fetch_telemetry()
    _age_cache(provider, claude_mod.MAX_STALE_SECONDS + 5)
    monkeypatch.setattr(claude_mod, "get_json", _rate_limited)
    with pytest.raises(ProviderError, match="rate limited"):
        provider.fetch_telemetry()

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


def _write_creds(path, token, expires_in, login_expires_in=86400):
    now = time.time()
    path.write_text(
        json.dumps(
            {
                "claudeAiOauth": {
                    "accessToken": token,
                    "expiresAt": (now + expires_in) * 1000,
                    "refreshTokenExpiresAt": (now + login_expires_in) * 1000,
                }
            }
        )
    )


def _fake_cli(tmp_path, body=""):
    cli = tmp_path / "bin" / "claude"
    cli.parent.mkdir()
    cli.write_text(f"#!/bin/sh\nenv > '{tmp_path}/env'\n{body}\n")
    cli.chmod(0o755)
    return cli


def test_expired_token_is_renewed_by_the_cli(provider, tmp_path, monkeypatch):
    fresh = tmp_path / "fresh.json"
    _write_creds(fresh, "new", 3600)
    _write_creds(provider._cred_path, "old", -10)
    provider._command = str(_fake_cli(tmp_path, f"cp '{fresh}' '{provider._cred_path}'"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "other")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/elsewhere")
    seen = []
    monkeypatch.setattr(
        claude_mod, "get_json", lambda u, h: seen.append(h["Authorization"]) or PAYLOAD
    )

    provider.fetch_telemetry()

    assert seen == ["Bearer new"]
    env = (tmp_path / "env").read_text().splitlines()
    assert f"CLAUDE_CONFIG_DIR={tmp_path}" in env
    assert not any(line.startswith("ANTHROPIC_API_KEY=") for line in env)


def test_failed_renewal_is_a_clear_error(provider, tmp_path):
    _write_creds(provider._cred_path, "old", -10)
    provider._command = str(_fake_cli(tmp_path))
    with pytest.raises(ProviderError, match="could not refresh"):
        provider.fetch_telemetry()


def test_expired_login_does_not_start_the_cli(provider, tmp_path):
    _write_creds(provider._cred_path, "old", -10, login_expires_in=-5)
    provider._command = str(_fake_cli(tmp_path))
    with pytest.raises(ProviderError, match="login expired"):
        provider.fetch_telemetry()
    assert not (tmp_path / "env").exists()


def test_default_account_leaves_config_dir_unset(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_mod, "DEFAULT_CREDENTIALS", tmp_path / ".credentials.json")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/elsewhere")
    claude_mod._invoke_claude_refresh(str(_fake_cli(tmp_path)), tmp_path, 10)
    assert "CLAUDE_CONFIG_DIR=" not in (tmp_path / "env").read_text()


def test_omarchy_account_wrapper_is_skipped(tmp_path, monkeypatch):
    wrapper = tmp_path / "omarchy" / "agent-accounts" / "bin" / "claude"
    wrapper.parent.mkdir(parents=True)
    wrapper.write_text("#!/bin/sh\n")
    wrapper.chmod(0o755)
    real = _fake_cli(tmp_path)
    monkeypatch.setenv("PATH", f"{wrapper.parent}:{real.parent}")
    assert claude_mod.resolve_claude_command("claude") == str(real)

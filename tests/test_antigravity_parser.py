"""Fixture-based tests for the Antigravity fetchAvailableModels parser."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from ai_usage_indicator.telemetry import (
    Confidence,
    Source,
    Telemetry,
    TelemetryValidationError,
)
from ai_usage_indicator.telemetry_parsers import snapshot_from_antigravity_models

OBSERVED = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)


def parse(fixture, name):
    return snapshot_from_antigravity_models(
        fixture("antigravity", name), observed_at=OBSERVED
    )


def test_collapses_shared_gemini_and_claude_gpt_pools(fixture):
    tel = parse(fixture, "available_models.json")
    assert tel.provider == "antigravity"
    assert tel.source is Source.OAUTH_API
    assert tel.confidence is Confidence.AUTHORITATIVE
    assert tel.observed_at == OBSERVED

    assert [w.id for w in tel.windows] == ["gemini", "claude"]

    gemini = tel.windows[0]
    assert gemini.name == "Gemini 5-hour"
    assert gemini.used_fraction == pytest.approx(1.0 - 0.9563093, abs=1e-6)
    assert gemini.remaining_fraction == pytest.approx(0.9563093, abs=1e-6)
    assert gemini.duration_seconds == 5 * 3600
    assert gemini.resets_at == datetime(2026, 11, 20, 15, 8, 5, tzinfo=timezone.utc)

    claude = tel.windows[1]
    assert claude.name == "Claude 5-hour"
    assert claude.used_fraction == 0.0
    assert claude.duration_seconds == 5 * 3600
    assert claude.resets_at == datetime(2026, 11, 20, 15, 11, 35, tzinfo=timezone.utc)

    assert tel.most_constrained().id == "gemini"


def test_includes_weekly_windows_from_quota_summary(fixture):
    tel = snapshot_from_antigravity_models(
        fixture("antigravity", "available_models.json"),
        summary=fixture("antigravity", "quota_summary.json"),
        observed_at=OBSERVED,
    )
    assert [w.id for w in tel.windows] == ["gemini", "claude", "claude_weekly"]
    weekly = tel.windows[2]
    assert weekly.name == "Claude wk"
    assert weekly.used_fraction == pytest.approx(0.35)
    assert weekly.duration_seconds == 7 * 86400
    assert weekly.resets_at == datetime(2026, 11, 27, 10, 19, 33, tzinfo=timezone.utc)
    assert tel.most_constrained().id == "claude_weekly"


def test_includes_gemini_and_claude_weekly_from_fetch_quota_status(fixture):
    tel = snapshot_from_antigravity_models(
        fixture("antigravity", "available_models.json"),
        summary=fixture("antigravity", "fetch_quota_status.json"),
        observed_at=OBSERVED,
    )
    assert [w.id for w in tel.windows] == [
        "gemini",
        "gemini_weekly",
        "claude",
        "claude_weekly",
    ]
    gemini_wk = tel.windows[1]
    assert gemini_wk.name == "Gemini wk"
    assert gemini_wk.used_fraction == pytest.approx(0.28)
    assert gemini_wk.duration_seconds == 7 * 86400
    assert gemini_wk.resets_at == datetime(2026, 11, 27, 10, 8, 5, tzinfo=timezone.utc)

    claude_wk = tel.windows[3]
    assert claude_wk.name == "Claude wk"
    assert claude_wk.used_fraction == pytest.approx(0.35)
    assert claude_wk.resets_at == datetime(2026, 11, 27, 15, 13, 24, tzinfo=timezone.utc)
    assert tel.most_constrained().id == "claude_weekly"


def test_parses_remote_get_user_quota_summary_and_reconciles_5h(fixture):
    tel = snapshot_from_antigravity_models(
        fixture("antigravity", "available_models.json"),
        summary=fixture("antigravity", "remote_quota_summary.json"),
        observed_at=OBSERVED,
    )
    assert [w.id for w in tel.windows] == [
        "gemini",
        "gemini_weekly",
        "claude",
        "claude_weekly",
    ]
    by_id = {w.id: w for w in tel.windows}
    # Summary reports higher 5h usage (16%) than available_models (4.4%), so summary wins.
    assert by_id["gemini"].used_fraction == pytest.approx(0.16)
    assert by_id["gemini"].resets_at == datetime(2026, 12, 4, 17, 39, 28, tzinfo=timezone.utc)
    assert by_id["gemini_weekly"].used_fraction == pytest.approx(0.32)
    assert by_id["gemini_weekly"].resets_at == datetime(
        2026, 12, 8, 7, 47, 38, tzinfo=timezone.utc
    )
    assert by_id["claude"].used_fraction == 0.0
    assert by_id["claude_weekly"].used_fraction == 0.0
    assert by_id["claude_weekly"].resets_at is None
    assert tel.most_constrained().id == "gemini_weekly"


def test_remote_summary_alone_populates_both_5h_and_weekly(fixture):
    tel = snapshot_from_antigravity_models(
        {"models": {}},
        summary=fixture("antigravity", "remote_quota_summary.json"),
        observed_at=OBSERVED,
    )
    assert [w.id for w in tel.windows] == [
        "gemini",
        "gemini_weekly",
        "claude",
        "claude_weekly",
    ]
    assert tel.most_constrained().id == "gemini_weekly"


def test_ignores_disabled_buckets_and_epoch_zero_reset_times():
    summary = {
        "summary": {
            "response": {
                "groups": [
                    {
                        "displayName": "Gemini Models",
                        "buckets": [
                            {
                                "bucketId": "gemini-weekly",
                                "window": "weekly",
                                "remainingFraction": 0.7,
                                "resetTime": "2026-12-08T07:47:38Z",
                            },
                            {
                                "bucketId": "gemini-5h",
                                "window": "5h",
                                "remainingFraction": 0.5,
                                "disabled": True,
                            },
                        ],
                    },
                    {
                        "displayName": "Claude and GPT models",
                        "buckets": [
                            {
                                "bucketId": "3p-weekly",
                                "window": "weekly",
                                "remainingFraction": 1,
                                "resetTime": "1970-01-01T00:00:00Z",
                            },
                            {
                                "bucketId": "3p-5h",
                                "window": "5h",
                                "resetTime": "1970-01-01T00:00:00Z",
                            },
                        ],
                    },
                ]
            }
        }
    }
    tel = snapshot_from_antigravity_models(
        {"models": {}}, summary=summary, observed_at=OBSERVED
    )
    assert [w.id for w in tel.windows] == ["gemini_weekly", "claude_weekly"]
    assert tel.windows[0].used_fraction == pytest.approx(0.3)
    assert tel.windows[1].used_fraction == 0.0
    assert tel.windows[1].resets_at is None


def test_preserves_distinct_pools_and_proto3_omitted_zero(fixture):
    tel = parse(fixture, "split_pools.json")
    by_id = {w.id: w for w in tel.windows}
    assert list(by_id) == ["gemini_pro", "gemini_flash", "claude", "gpt"]

    # Omitted remainingFraction alongside resetTime means exhausted (100% used).
    assert by_id["gemini_pro"].used_fraction == 1.0
    assert by_id["gemini_pro"].remaining_fraction == 0.0
    assert by_id["gemini_flash"].used_fraction == pytest.approx(0.2)
    assert by_id["claude"].used_fraction == pytest.approx(0.6)
    assert by_id["gpt"].used_fraction == pytest.approx(0.1)
    assert tel.most_constrained().id == "gemini_pro"


def test_round_trips_through_envelope(fixture):
    tel = parse(fixture, "available_models.json")
    assert Telemetry.from_envelope(tel.to_envelope()) == tel


def test_invalid_remaining_fraction_out_of_range_raises():
    payload = {
        "models": {
            "gemini-2.5-pro": {
                "displayName": "Gemini 2.5 Pro",
                "quotaInfo": {"remainingFraction": 1.5},
            }
        }
    }
    with pytest.raises(TelemetryValidationError):
        snapshot_from_antigravity_models(payload, observed_at=OBSERVED)


def test_empty_or_missing_models_raises():
    with pytest.raises(TelemetryValidationError):
        snapshot_from_antigravity_models({}, observed_at=OBSERVED)
    with pytest.raises(TelemetryValidationError):
        snapshot_from_antigravity_models({"models": {}}, observed_at=OBSERVED)
    with pytest.raises(TelemetryValidationError):
        snapshot_from_antigravity_models([], observed_at=OBSERVED)

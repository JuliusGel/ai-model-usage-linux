"""Tests for plan config persistence, secret redaction, state updates, and CLI subcommands."""

from __future__ import annotations

import io
import json
import stat
import tomllib

import pytest

from ai_usage_indicator import __main__ as cli_module
from ai_usage_indicator import config as config_module
from ai_usage_indicator import state as state_module
from ai_usage_indicator.config import (
    Config,
    add_provider,
    config_to_public_dict,
    remove_provider,
    save_config,
    serialize_config,
    set_refresh_seconds,
    update_provider,
)
from ai_usage_indicator.state import (
    build_state,
    prune_state_providers,
    upsert_state_provider,
    write_plans_snapshot,
    write_state,
)
from ai_usage_indicator.usage import UsageRecord


@pytest.fixture
def isolated_xdg(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "config" / "ai-usage-indicator"
    cfg_path = cfg_dir / "config.toml"
    cache_dir = tmp_path / "cache" / "ai-usage-indicator"
    monkeypatch.setattr(config_module, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(config_module, "CONFIG_PATH", cfg_path)
    monkeypatch.setattr(state_module, "STATE_DIR", cache_dir)
    monkeypatch.setattr(state_module, "STATE_PATH", cache_dir / "state.json")
    monkeypatch.setattr(state_module, "PLANS_PATH", cache_dir / "plans.json")
    monkeypatch.setattr(cli_module, "STATE_PATH", cache_dir / "state.json")
    return tmp_path, cfg_path, cache_dir


def test_serialize_config_round_trips_all_value_types():
    cfg = Config(
        refresh_seconds=120,
        auto_refresh=True,
        providers=[
            {
                "id": "claude-work",
                "type": "claude",
                "display_name": 'Claude "Work" \\ HQ',
                "credentials_path": "/home/me/.claude/work.json",
            },
            {
                "id": "grok",
                "type": "grok",
                "display_name": "Grok Team",
                "management_key": "xai-secret-value",
                "allowance_usd": 150,
                "timeout_seconds": 12.5,
            },
        ],
    )
    rendered = serialize_config(cfg)
    parsed = tomllib.loads(rendered)
    assert parsed["refresh_seconds"] == 120
    assert parsed["auto_refresh"] is True
    assert parsed["providers"] == cfg.providers


def test_save_config_writes_atomically_with_0600_perms(isolated_xdg):
    _, cfg_path, _ = isolated_xdg
    cfg = Config(
        refresh_seconds=180,
        providers=[{"id": "grok", "type": "grok", "management_key": "xai-top-secret"}],
    )
    save_config(cfg)
    assert cfg_path.exists()
    mode = stat.S_IMODE(cfg_path.stat().st_mode)
    assert mode == 0o600
    reloaded = config_module.load_config(create=False)
    assert reloaded.refresh_seconds == 180
    assert reloaded.providers[0]["management_key"] == "xai-top-secret"


def test_add_provider_generates_unique_ids_and_validates():
    cfg = Config(providers=[{"id": "claude", "type": "claude", "display_name": "Claude"}])
    second = add_provider(cfg, "claude", display_name="Claude Work")
    assert second["id"] == "claude-2"
    assert second["display_name"] == "Claude Work"

    mock_entry = add_provider(
        cfg, "mock", provider_id="demo", options={"used": "25", "limit": "100.5"}
    )
    assert mock_entry["used"] == 25
    assert mock_entry["limit"] == 100.5

    with pytest.raises(ValueError, match="already exists"):
        add_provider(cfg, "claude", provider_id="claude")
    with pytest.raises(ValueError, match="Invalid provider id"):
        add_provider(cfg, "claude", provider_id="../evil")
    with pytest.raises(ValueError, match="Unsupported provider type"):
        add_provider(cfg, "nonexistent")
    with pytest.raises(ValueError, match="non-negative"):
        add_provider(cfg, "mock", options={"used": "-5"})


def test_update_and_remove_provider_preserve_untouched_secrets():
    cfg = Config(
        providers=[
            {
                "id": "grok",
                "type": "grok",
                "display_name": "Grok",
                "management_key": "xai-keep-me",
                "team_id": "team-1",
            }
        ]
    )
    updated = update_provider(
        cfg,
        "grok",
        display_name="Grok Pro",
        options={"allowance_usd": "200"},
        unset=["team_id"],
    )
    assert updated["display_name"] == "Grok Pro"
    assert updated["management_key"] == "xai-keep-me"
    assert updated["allowance_usd"] == 200
    assert "team_id" not in updated

    removed = remove_provider(cfg, "grok")
    assert removed["id"] == "grok"
    assert cfg.providers == []

    with pytest.raises(KeyError):
        remove_provider(cfg, "grok")


def test_public_dict_and_plans_snapshot_redact_secrets(isolated_xdg):
    _, _, cache_dir = isolated_xdg
    cfg = Config(
        providers=[
            {
                "id": "grok",
                "type": "grok",
                "display_name": "Grok",
                "management_key": "xai-never-leak-this",
                "allowance_usd": 150,
            }
        ]
    )
    public = config_to_public_dict(cfg)
    assert "xai-never-leak-this" not in json.dumps(public)
    assert public["providers"][0]["has_management_key"] is True
    assert public["providers"][0]["secret_options"] == ["management_key"]
    assert public["providers"][0]["options"] == {"allowance_usd": 150}

    write_plans_snapshot(cfg)
    raw = (cache_dir / "plans.json").read_text(encoding="utf-8")
    assert "xai-never-leak-this" not in raw


def test_prune_and_upsert_state_preserve_contract(isolated_xdg):
    _, _, cache_dir = isolated_xdg
    rec_a = UsageRecord(provider_id="claude", display_name="Claude", used=20, limit=100)
    rec_b = UsageRecord(provider_id="grok", display_name="Grok", used=60, limit=100)
    write_state([rec_a, rec_b])

    pruned = prune_state_providers(["claude"])
    assert set(pruned) == {"updated_at", "providers"}
    assert [p["id"] for p in pruned["providers"]] == ["claude"]

    rec_c = UsageRecord(provider_id="demo", display_name="Demo", used=45, limit=100)
    upserted = upsert_state_provider(rec_c, ["demo", "claude"])
    assert [p["id"] for p in upserted["providers"]] == ["demo", "claude"]

    emptied = prune_state_providers([])
    assert emptied["providers"] == []
    assert emptied["updated_at"] > 0
    assert json.loads((cache_dir / "state.json").read_text()) == emptied


def test_set_refresh_seconds_bounds():
    cfg = Config()
    assert set_refresh_seconds(cfg, 60) == 60
    with pytest.raises(ValueError):
        set_refresh_seconds(cfg, 10)
    with pytest.raises(ValueError):
        set_refresh_seconds(cfg, 999999)


def test_cli_plans_add_update_remove_toggle_and_refresh(isolated_xdg, monkeypatch, capsys):
    _, cfg_path, cache_dir = isolated_xdg

    # Read-only list does not create config.toml.
    assert cli_module.main(["plans", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert not cfg_path.exists()
    assert len(listed["providers"]) == 4

    # Seed state.json with one provider so add/remove exercise fast single-provider path.
    write_state([UsageRecord(provider_id="claude", display_name="Claude", used=10, limit=100)])

    # Add a mock plan and verify config.toml, plans.json, and state.json all update.
    assert (
        cli_module.main(
            [
                "plans",
                "add",
                "mock",
                "--id",
                "demo",
                "--name",
                "Demo Plan",
                "--option",
                "used=35",
                "--option",
                "limit=100",
                "--json",
            ]
        )
        == 0
    )
    add_out = json.loads(capsys.readouterr().out)
    assert add_out["added"] == "demo"
    assert cfg_path.exists()
    state_after_add = json.loads((cache_dir / "state.json").read_text())
    demo_row = next(p for p in state_after_add["providers"] if p["id"] == "demo")
    assert demo_row["percent"] == 35
    assert demo_row["display_name"] == "Demo Plan"

    # Update Grok via --stdin-json with a secret management_key and verify redaction.
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(
            json.dumps(
                {
                    "display_name": "Grok Team",
                    "options": {"management_key": "xai-stdin-secret"},
                }
            )
        ),
    )
    assert cli_module.main(["plans", "update", "grok", "--stdin-json", "--no-refresh", "--json"]) == 0
    upd_raw = capsys.readouterr().out
    assert "xai-stdin-secret" not in upd_raw
    upd_out = json.loads(upd_raw)
    grok_public = next(p for p in upd_out["plans"]["providers"] if p["id"] == "grok")
    assert grok_public["display_name"] == "Grok Team"
    assert grok_public["has_management_key"] is True
    assert "xai-stdin-secret" in cfg_path.read_text()

    # Remove demo and verify it disappears immediately from state.json and plans.json.
    assert cli_module.main(["plans", "remove", "demo", "--json"]) == 0
    capsys.readouterr()
    state_after_remove = json.loads((cache_dir / "state.json").read_text())
    assert all(p["id"] != "demo" for p in state_after_remove["providers"])
    plans_after_remove = json.loads((cache_dir / "plans.json").read_text())
    assert all(p["id"] != "demo" for p in plans_after_remove["providers"])

    # Toggle grok off, then back on (with --no-refresh so we don't hit network).
    assert cli_module.main(["plans", "toggle", "grok", "--no-refresh", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["action"] == "removed"
    assert cli_module.main(["plans", "toggle", "grok", "--no-refresh", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["action"] == "added"

    # Update refresh interval.
    assert cli_module.main(["plans", "set-refresh", "120", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["refresh_seconds"] == 120
    assert config_module.load_config(create=False).refresh_seconds == 120

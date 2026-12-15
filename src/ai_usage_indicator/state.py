"""Backend → extension contract.

The Python service writes two small JSON snapshots in XDG cache:
- ``state.json``: current usage rows for active providers (unchanged contract).
- ``plans.json``: secret-redacted view of configured plans + provider catalog, so front
  ends can render the Manage Plans UI reactively via a FileView / FileMonitor.

The paths are derived the same way on all sides (XDG cache dir), so keep them in sync
with extension.js and Panel.qml if they ever change.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from ai_usage_indicator.config import Config, config_to_public_dict
from ai_usage_indicator.usage import UsageRecord

STATE_DIR = (
    Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "ai-usage-indicator"
)
STATE_PATH = STATE_DIR / "state.json"
PLANS_PATH = STATE_DIR / "plans.json"


def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(path)


def record_to_dict(rec: UsageRecord) -> dict:
    return {
        "id": rec.provider_id,
        "display_name": rec.display_name,
        "percent": rec.percent,  # int 0-100, or null if unknown
        "pressure": rec.pressure.value,  # normal | warning | near-limit | unknown
        "label": rec.label or rec.detail_text(),
        "detail": rec.detail_text(),
        "reset_text": rec.reset_text(),
        "error": rec.error,
    }


def build_state(records: list[UsageRecord]) -> dict:
    return {
        "updated_at": int(time.time()),
        "providers": [record_to_dict(r) for r in records],
    }


def read_state() -> dict | None:
    """Read the current state.json if present and valid, else None."""
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def write_state(records: list[UsageRecord]) -> dict:
    """Atomically write the snapshot so the extension never reads a half-written file."""
    state = build_state(records)
    _write_json_atomic(STATE_PATH, state)
    return state


def prune_state_providers(ordered_ids: list[str]) -> dict:
    """Drop removed providers from state.json immediately without waiting for a network fetch."""
    existing = read_state() or {}
    by_id = {
        str(row.get("id")): row
        for row in existing.get("providers", [])
        if isinstance(row, dict) and row.get("id")
    }
    ordered_rows = [by_id[pid] for pid in ordered_ids if pid in by_id]
    updated_at = existing.get("updated_at")
    if not isinstance(updated_at, (int, float)) or updated_at <= 0:
        updated_at = int(time.time())
    state = {
        "updated_at": int(updated_at),
        "providers": ordered_rows,
    }
    _write_json_atomic(STATE_PATH, state)
    return state


def upsert_state_provider(record: UsageRecord, ordered_ids: list[str]) -> dict:
    """Insert or replace one provider row in state.json while keeping peers intact."""
    existing = read_state() or {}
    by_id = {
        str(row.get("id")): row
        for row in existing.get("providers", [])
        if isinstance(row, dict) and row.get("id")
    }
    by_id[record.provider_id] = record_to_dict(record)
    ordered_rows = [by_id[pid] for pid in ordered_ids if pid in by_id]
    state = {
        "updated_at": int(time.time()),
        "providers": ordered_rows,
    }
    _write_json_atomic(STATE_PATH, state)
    return state


def write_plans_snapshot(config: Config) -> dict:
    """Atomically write the secret-redacted configured plans + catalog snapshot."""
    snapshot = config_to_public_dict(config)
    _write_json_atomic(PLANS_PATH, snapshot)
    return snapshot

"""Backend service and plan management CLI.

Usage:
    ai-usage-indicator                     # run forever, reloading config.toml live
    ai-usage-indicator --once              # fetch once, write state.json + plans.json, exit
    ai-usage-indicator plans list [--json] # inspect configured plans and catalog
    ai-usage-indicator plans add <type>    # add a plan to config.toml and update state
    ai-usage-indicator plans update <id>   # update plan display name or options
    ai-usage-indicator plans remove <id>   # remove a plan from config.toml and state
    ai-usage-indicator plans toggle <type> # add or remove a built-in plan
    ai-usage-indicator plans set-refresh N # update refresh_seconds in config.toml
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any

from ai_usage_indicator import config as config_module
from ai_usage_indicator.config import (
    MIN_REFRESH_SECONDS,
    Config,
    add_provider,
    config_to_public_dict,
    load_config,
    remove_provider,
    save_config,
    set_refresh_seconds,
    update_provider,
)
from ai_usage_indicator.providers import build_provider
from ai_usage_indicator.state import (
    STATE_PATH,
    prune_state_providers,
    read_state,
    upsert_state_provider,
    write_plans_snapshot,
    write_state,
)

MIN_INTERVAL = MIN_REFRESH_SECONDS
_CONFIG_POLL_SECONDS = 1.0


def build_providers(cfg: Config) -> list:
    providers = []
    for entry in cfg.providers:
        try:
            # Authentication is lazy so missing/expired CLI auth becomes an error row.
            providers.append(build_provider(entry))
        except Exception as exc:  # noqa: BLE001 - a bad entry shouldn't kill the service
            print(f"[ai-usage-indicator] skipping provider {entry!r}: {exc}", file=sys.stderr)
    return providers


def fetch_all(providers) -> list:
    return [p.safe_fetch() for p in providers]


def _config_mtime_ns() -> int | None:
    try:
        return config_module.CONFIG_PATH.stat().st_mtime_ns
    except OSError:
        return None


def _ordered_ids(cfg: Config) -> list[str]:
    return [str(entry.get("id") or entry.get("type") or "") for entry in cfg.providers]


def _parse_option_pairs(pairs: list[str] | None) -> dict[str, Any]:
    options: dict[str, Any] = {}
    for raw in pairs or []:
        if "=" not in raw:
            raise ValueError(f"Expected KEY=VALUE for --option, got {raw!r}")
        key, value = raw.split("=", 1)
        options[key.strip()] = value
    return options


def _read_stdin_payload(use_stdin: bool) -> dict[str, Any]:
    if not use_stdin:
        return {}
    raw = sys.stdin.read().strip()
    if not raw:
        return {}
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("--stdin-json payload must be a JSON object")
    return payload


def _refresh_single_or_all(cfg: Config, entry: dict[str, Any]) -> None:
    ordered = _ordered_ids(cfg)
    if read_state() is None:
        write_state(fetch_all(build_providers(cfg)))
        return
    try:
        provider = build_provider(entry)
    except Exception as exc:  # noqa: BLE001
        print(f"[ai-usage-indicator] could not build provider {entry!r}: {exc}", file=sys.stderr)
        return
    upsert_state_provider(provider.safe_fetch(), ordered)


def _handle_plans(args: argparse.Namespace) -> int:
    action = args.plans_action

    if action == "sync":
        cfg = load_config(create=False)
        snapshot = write_plans_snapshot(cfg)
        if args.json:
            print(json.dumps(snapshot, indent=2))
        return 0

    if action == "list":
        cfg = load_config(create=False)
        public = config_to_public_dict(cfg)
        if args.json:
            print(json.dumps(public, indent=2))
        else:
            print(f"Config: {public['config_path']} (refresh every {public['refresh_seconds']}s)")
            if not public["providers"]:
                print("Configured plans: (none)")
            else:
                print("Configured plans:")
                for item in public["providers"]:
                    extras = []
                    if item.get("has_management_key"):
                        extras.append("management_key set")
                    for key, val in item.get("options", {}).items():
                        extras.append(f"{key}={val}")
                    suffix = f" ({', '.join(extras)})" if extras else ""
                    print(f"  - {item['id']} [{item['type']}]: {item['display_name']}{suffix}")
            print("Available types: " + ", ".join(c["type"] for c in public["catalog"]))
        return 0

    cfg = load_config(create=True)

    if action == "add":
        payload = _read_stdin_payload(args.stdin_json)
        options = dict(payload.get("options") or {})
        options.update(_parse_option_pairs(args.option))
        provider_id = args.id if args.id is not None else payload.get("id")
        display_name = args.name if args.name is not None else payload.get("display_name")
        entry = add_provider(
            cfg,
            args.type,
            provider_id=provider_id,
            display_name=display_name,
            options=options,
        )
        save_config(cfg)
        snapshot = write_plans_snapshot(cfg)
        if not args.no_refresh:
            _refresh_single_or_all(cfg, entry)
        if args.json:
            print(json.dumps({"added": entry["id"], "plans": snapshot}, indent=2))
        else:
            print(f"Added plan {entry['id']} ({entry['type']})")
        return 0

    if action == "update":
        payload = _read_stdin_payload(args.stdin_json)
        options = dict(payload.get("options") or {})
        options.update(_parse_option_pairs(args.option))
        unset = list(payload.get("unset") or []) + list(args.unset or [])
        display_name = args.name if args.name is not None else payload.get("display_name")
        entry = update_provider(
            cfg,
            args.id,
            display_name=display_name,
            options=options,
            unset=unset,
        )
        save_config(cfg)
        snapshot = write_plans_snapshot(cfg)
        if not args.no_refresh:
            _refresh_single_or_all(cfg, entry)
        if args.json:
            print(json.dumps({"updated": entry["id"], "plans": snapshot}, indent=2))
        else:
            print(f"Updated plan {entry['id']}")
        return 0

    if action == "remove":
        removed = remove_provider(cfg, args.id)
        save_config(cfg)
        snapshot = write_plans_snapshot(cfg)
        if not args.no_refresh:
            prune_state_providers(_ordered_ids(cfg))
        if args.json:
            print(json.dumps({"removed": removed.get("id"), "plans": snapshot}, indent=2))
        else:
            print(f"Removed plan {removed.get('id')}")
        return 0

    if action == "toggle":
        target = str(args.target or "").strip()
        existing = next(
            (
                entry
                for entry in cfg.providers
                if (entry.get("id") or entry.get("type")) == target
            ),
            None,
        )
        if existing is None:
            existing = next(
                (entry for entry in cfg.providers if entry.get("type") == target),
                None,
            )
        if existing is not None:
            pid = str(existing.get("id") or existing.get("type"))
            remove_provider(cfg, pid)
            save_config(cfg)
            snapshot = write_plans_snapshot(cfg)
            if not args.no_refresh:
                prune_state_providers(_ordered_ids(cfg))
            if args.json:
                print(json.dumps({"action": "removed", "id": pid, "plans": snapshot}, indent=2))
            else:
                print(f"Removed plan {pid}")
        else:
            entry = add_provider(cfg, target)
            save_config(cfg)
            snapshot = write_plans_snapshot(cfg)
            if not args.no_refresh:
                _refresh_single_or_all(cfg, entry)
            if args.json:
                print(json.dumps({"action": "added", "id": entry["id"], "plans": snapshot}, indent=2))
            else:
                print(f"Added plan {entry['id']} ({entry['type']})")
        return 0

    if action == "set-refresh":
        seconds = set_refresh_seconds(cfg, args.seconds)
        save_config(cfg)
        snapshot = write_plans_snapshot(cfg)
        if args.json:
            print(json.dumps({"refresh_seconds": seconds, "plans": snapshot}, indent=2))
        else:
            print(f"Refresh interval set to {seconds}s")
        return 0

    raise ValueError(f"Unknown plans action: {action!r}")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ai-usage-indicator")
    parser.add_argument(
        "--once", action="store_true", help="fetch once, write state, and exit"
    )
    subparsers = parser.add_subparsers(dest="command")

    plans = subparsers.add_parser("plans", help="manage configured AI usage plans")
    plans_sub = plans.add_subparsers(dest="plans_action", required=True)

    p_list = plans_sub.add_parser("list", help="list configured plans and supported types")
    p_list.add_argument("--json", action="store_true", help="output JSON")

    p_sync = plans_sub.add_parser("sync", help="refresh cached plans.json snapshot from config.toml")
    p_sync.add_argument("--json", action="store_true", help="output JSON")

    p_add = plans_sub.add_parser("add", help="add a provider plan to config.toml")
    p_add.add_argument("type", help="provider type (claude, codex, grok, antigravity, mock)")
    p_add.add_argument("--id", help="unique plan id (defaults to type, or type-2, ...)")
    p_add.add_argument("--name", help="display name shown in the bar and popup")
    p_add.add_argument(
        "--option",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="provider-specific option (repeatable)",
    )
    p_add.add_argument(
        "--stdin-json",
        action="store_true",
        help="read JSON {id, display_name, options} from stdin (safe for secrets)",
    )
    p_add.add_argument(
        "--no-refresh", action="store_true", help="only update config.toml and plans.json"
    )
    p_add.add_argument("--json", action="store_true", help="output JSON")

    p_update = plans_sub.add_parser("update", help="update an existing plan in config.toml")
    p_update.add_argument("id", help="plan id to update")
    p_update.add_argument("--name", help="new display name")
    p_update.add_argument(
        "--option",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="option to set (empty value clears the key; repeatable)",
    )
    p_update.add_argument(
        "--unset",
        action="append",
        default=[],
        metavar="KEY",
        help="option key to remove (repeatable)",
    )
    p_update.add_argument(
        "--stdin-json",
        action="store_true",
        help="read JSON {display_name, options, unset} from stdin (safe for secrets)",
    )
    p_update.add_argument(
        "--no-refresh", action="store_true", help="only update config.toml and plans.json"
    )
    p_update.add_argument("--json", action="store_true", help="output JSON")

    p_remove = plans_sub.add_parser("remove", help="remove a plan from config.toml")
    p_remove.add_argument("id", help="plan id to remove")
    p_remove.add_argument(
        "--no-refresh", action="store_true", help="only update config.toml and plans.json"
    )
    p_remove.add_argument("--json", action="store_true", help="output JSON")

    p_toggle = plans_sub.add_parser("toggle", help="toggle a plan on or off by id or type")
    p_toggle.add_argument("target", help="plan id or provider type")
    p_toggle.add_argument(
        "--no-refresh", action="store_true", help="only update config.toml and plans.json"
    )
    p_toggle.add_argument("--json", action="store_true", help="output JSON")

    p_refresh = plans_sub.add_parser("set-refresh", help="set refresh interval in seconds")
    p_refresh.add_argument("seconds", type=int, help="refresh interval (30–86400 seconds)")
    p_refresh.add_argument("--json", action="store_true", help="output JSON")

    return parser


def _sleep_watching_config(interval: float, last_mtime: int | None) -> bool:
    """Sleep up to ``interval`` seconds, waking early if config.toml changes."""
    deadline = time.monotonic() + interval
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(_CONFIG_POLL_SECONDS, remaining))
        if _config_mtime_ns() != last_mtime:
            return True


def _run_once() -> None:
    cfg = load_config()
    write_plans_snapshot(cfg)
    providers = build_providers(cfg)
    write_state(fetch_all(providers))
    print(f"wrote {STATE_PATH}")


def _run_service() -> None:
    cfg = load_config()
    interval = max(MIN_INTERVAL, cfg.refresh_seconds)
    print(f"[ai-usage-indicator] service started; refresh every {interval}s -> {STATE_PATH}")
    while True:
        mtime_before = _config_mtime_ns()
        try:
            cfg = load_config()
        except Exception as exc:  # noqa: BLE001 - keep running on transient bad edit
            print(f"[ai-usage-indicator] could not load config: {exc}", file=sys.stderr)
            _sleep_watching_config(min(interval, 10.0), mtime_before)
            continue

        write_plans_snapshot(cfg)
        providers = build_providers(cfg)
        records = fetch_all(providers)

        # Guard against overwriting a concurrent `plans add/remove` that happened mid-fetch.
        if _config_mtime_ns() != mtime_before:
            continue

        write_state(records)
        interval = max(MIN_INTERVAL, cfg.refresh_seconds)
        _sleep_watching_config(interval, mtime_before)


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "plans":
        try:
            return _handle_plans(args)
        except (KeyError, ValueError, json.JSONDecodeError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    if args.once:
        _run_once()
        return 0

    _run_service()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

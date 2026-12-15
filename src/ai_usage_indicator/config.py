"""Config loading, catalog metadata, and atomic TOML persistence.

Lives in ~/.config/ai-usage-indicator/, never in the repo.
The config file is TOML. On first run a default config is written with 0600 perms so
secrets added later (such as Grok's optional management_key) stay private.
"""

from __future__ import annotations

import copy
import math
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "ai-usage-indicator"
CONFIG_PATH = CONFIG_DIR / "config.toml"

DEFAULT_REFRESH_SECONDS = 300
MIN_REFRESH_SECONDS = 30

# Keys that must never be echoed into world-readable caches (plans.json / state.json)
# or CLI listings.
SECRET_OPTION_KEYS = frozenset({"management_key"})

_PROVIDER_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
_OPTION_KEY_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_-]{0,63}$")
_BARE_TOML_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_NUMERIC_OPTIONS = frozenset(
    {"allowance_usd", "used", "limit", "reset_in_hours", "timeout_seconds"}
)

PROVIDER_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "type": "claude",
        "default_id": "claude",
        "display_name": "Claude",
        "description": "Claude Code plan usage (5h + weekly)",
        "options": [
            {
                "key": "credentials_path",
                "label": "Credentials file",
                "type": "path",
                "secret": False,
                "placeholder": "~/.claude/.credentials.json",
            },
        ],
    },
    {
        "type": "codex",
        "default_id": "codex",
        "display_name": "Codex",
        "description": "Codex CLI / ChatGPT plan usage",
        "options": [
            {
                "key": "command",
                "label": "CLI command",
                "type": "string",
                "secret": False,
                "placeholder": "codex",
            },
            {
                "key": "codex_home",
                "label": "Codex home directory",
                "type": "path",
                "secret": False,
                "placeholder": "~/.codex",
            },
        ],
    },
    {
        "type": "grok",
        "default_id": "grok",
        "display_name": "Grok",
        "description": "Grok / SuperGrok / xAI Team usage",
        "options": [
            {
                "key": "management_key",
                "label": "xAI Management API key (Team)",
                "type": "string",
                "secret": True,
                "placeholder": "xai-...",
            },
            {
                "key": "team_id",
                "label": "Team ID",
                "type": "string",
                "secret": False,
                "placeholder": "Auto-detected from auth.json",
            },
            {
                "key": "allowance_usd",
                "label": "Local fallback allowance (USD)",
                "type": "number",
                "secret": False,
                "placeholder": "150",
            },
            {
                "key": "auth_path",
                "label": "Auth file",
                "type": "path",
                "secret": False,
                "placeholder": "~/.grok/auth.json",
            },
        ],
    },
    {
        "type": "antigravity",
        "default_id": "antigravity",
        "display_name": "Antigravity",
        "description": "Google Antigravity CLI quota (Gemini + Claude)",
        "options": [
            {
                "key": "command",
                "label": "CLI command",
                "type": "string",
                "secret": False,
                "placeholder": "agy",
            },
            {
                "key": "project",
                "label": "Project ID",
                "type": "string",
                "secret": False,
                "placeholder": "Optional",
            },
        ],
    },
    {
        "type": "mock",
        "default_id": "mock",
        "display_name": "Mock",
        "description": "Static test plan (no credentials)",
        "options": [
            {
                "key": "used",
                "label": "Used",
                "type": "number",
                "secret": False,
                "placeholder": "42",
            },
            {
                "key": "limit",
                "label": "Limit",
                "type": "number",
                "secret": False,
                "placeholder": "100",
            },
            {
                "key": "reset_in_hours",
                "label": "Reset in hours",
                "type": "number",
                "secret": False,
                "placeholder": "4",
            },
        ],
    },
)

_CATALOG_BY_TYPE: dict[str, dict[str, Any]] = {
    item["type"]: item for item in PROVIDER_CATALOG
}

# Default: the real providers. They read tokens the official CLIs already store locally —
# no credentials live here. `type = "mock"` is still available for testing.
DEFAULT_CONFIG_TOML = """\
# ai-usage-indicator configuration
# Providers are additive — add a [[providers]] block with a supported `type`
# (claude, codex, grok, antigravity, mock). Authentication remains owned by the official CLIs.
refresh_seconds = 300

[[providers]]
id = "claude"
type = "claude"
display_name = "Claude"

[[providers]]
id = "codex"
type = "codex"
display_name = "Codex"

[[providers]]
id = "grok"
type = "grok"
display_name = "Grok"
# Team accounts get no plan percent from Grok's CLI endpoint. Point the adapter at
# the xAI Management API (what console.x.ai shows) for real spend and the team's
# credit total. Create the key at console.x.ai -> Settings -> Management Keys; the
# Grok CLI's own OAuth token cannot reach billing. Also read from $XAI_MANAGEMENT_KEY.
# management_key = "xai-..."
# team_id = "..."          # optional; defaults to the team in ~/.grok/auth.json
# Fallback when no management key is set: local CLI spend against this USD allowance.
# Under-reports — it cannot see web-app usage or other machines.
# allowance_usd = 150

[[providers]]
id = "antigravity"
type = "antigravity"
display_name = "Antigravity"
"""


@dataclass
class Config:
    refresh_seconds: int = DEFAULT_REFRESH_SECONDS
    providers: list[dict] = field(default_factory=list)
    # Retained only so an old config still parses. Grok OIDC refresh is always on
    # when auth.json still has a refresh_token; this flag is not consulted.
    auto_refresh: bool = False


def get_provider_catalog() -> list[dict[str, Any]]:
    """Return a deep copy of the supported provider catalog metadata."""
    return copy.deepcopy(list(PROVIDER_CATALOG))


def validate_provider_id(provider_id: str) -> str:
    """Validate a provider id (also used as an icon basename)."""
    cleaned = str(provider_id or "").strip()
    if not cleaned or ".." in cleaned or not _PROVIDER_ID_RE.match(cleaned):
        raise ValueError(
            f"Invalid provider id {provider_id!r}: use letters, digits, '.', '_' or '-'."
        )
    return cleaned


def _coerce_option(key: str, value: Any) -> Any:
    if not _OPTION_KEY_RE.match(key):
        raise ValueError(f"Invalid option key {key!r}")
    if key in ("id", "type"):
        raise ValueError(f"Option key {key!r} cannot be set via options")
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if key in _NUMERIC_OPTIONS:
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return None
            try:
                num = float(stripped)
            except ValueError as exc:
                raise ValueError(f"Option {key!r} must be a number") from exc
        elif isinstance(value, (int, float)):
            num = float(value)
        else:
            raise ValueError(f"Option {key!r} must be a number")
        if not math.isfinite(num) or num < 0:
            raise ValueError(f"Option {key!r} must be a non-negative finite number")
        return int(num) if num.is_integer() else num
    if isinstance(value, str):
        stripped = value.strip()
        return stripped if stripped else None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"Option {key!r} must be finite")
        return value
    raise ValueError(f"Unsupported value type for option {key!r}")


def _next_unique_id(base_id: str, existing_ids: set[str]) -> str:
    if base_id not in existing_ids:
        return base_id
    idx = 2
    while f"{base_id}-{idx}" in existing_ids:
        idx += 1
    return f"{base_id}-{idx}"


def add_provider(
    config: Config,
    provider_type: str,
    *,
    provider_id: str | None = None,
    display_name: str | None = None,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Append a validated provider entry to ``config.providers`` and return it."""
    ptype = str(provider_type or "").strip().lower()
    spec = _CATALOG_BY_TYPE.get(ptype)
    if spec is None:
        supported = ", ".join(item["type"] for item in PROVIDER_CATALOG)
        raise ValueError(f"Unsupported provider type {provider_type!r} (expected one of: {supported})")

    existing_ids = {str(entry.get("id") or entry.get("type") or "") for entry in config.providers}
    if provider_id is not None and str(provider_id).strip():
        pid = validate_provider_id(provider_id)
        if pid in existing_ids:
            raise ValueError(f"Plan id {pid!r} already exists")
    else:
        pid = _next_unique_id(spec["default_id"], existing_ids)

    name = str(display_name).strip() if display_name is not None and str(display_name).strip() else spec["display_name"]
    entry: dict[str, Any] = {
        "id": pid,
        "type": ptype,
        "display_name": name,
    }
    for key, raw_val in (options or {}).items():
        if key == "display_name":
            if isinstance(raw_val, str) and raw_val.strip():
                entry["display_name"] = raw_val.strip()
            continue
        coerced = _coerce_option(key, raw_val)
        if coerced is not None:
            entry[key] = coerced

    config.providers.append(entry)
    return entry


def update_provider(
    config: Config,
    provider_id: str,
    *,
    display_name: str | None = None,
    options: dict[str, Any] | None = None,
    unset: list[str] | None = None,
) -> dict[str, Any]:
    """Update an existing provider entry in place, preserving untouched keys."""
    target = next(
        (entry for entry in config.providers if (entry.get("id") or entry.get("type")) == provider_id),
        None,
    )
    if target is None:
        raise KeyError(f"Plan {provider_id!r} not found")

    if display_name is not None and str(display_name).strip():
        target["display_name"] = str(display_name).strip()

    for key in unset or []:
        if key in ("id", "type"):
            raise ValueError(f"Cannot unset {key!r}")
        target.pop(key, None)

    for key, raw_val in (options or {}).items():
        if key == "display_name":
            if isinstance(raw_val, str) and raw_val.strip():
                target["display_name"] = raw_val.strip()
            continue
        coerced = _coerce_option(key, raw_val)
        if coerced is None:
            target.pop(key, None)
        else:
            target[key] = coerced

    return target


def remove_provider(config: Config, provider_id: str) -> dict[str, Any]:
    """Remove a provider entry by id and return the removed dict."""
    for idx, entry in enumerate(config.providers):
        if (entry.get("id") or entry.get("type")) == provider_id:
            return config.providers.pop(idx)
    raise KeyError(f"Plan {provider_id!r} not found")


def set_refresh_seconds(config: Config, seconds: int) -> int:
    """Validate and update ``config.refresh_seconds``."""
    try:
        value = int(seconds)
    except (TypeError, ValueError) as exc:
        raise ValueError("refresh_seconds must be an integer") from exc
    if value < MIN_REFRESH_SECONDS or value > 86400:
        raise ValueError(f"refresh_seconds must be between {MIN_REFRESH_SECONDS} and 86400")
    config.refresh_seconds = value
    return value


def config_to_public_dict(config: Config, *, config_path: Path | None = None) -> dict[str, Any]:
    """Return a JSON-serializable, secret-redacted view of config + catalog."""
    public_providers: list[dict[str, Any]] = []
    for entry in config.providers:
        ptype = str(entry.get("type") or "")
        pid = str(entry.get("id") or ptype)
        spec = _CATALOG_BY_TYPE.get(ptype)
        default_name = spec["display_name"] if spec else pid.title()
        display_name = str(entry.get("display_name") or default_name)

        public_options: dict[str, Any] = {}
        secret_options: list[str] = []
        for key, value in entry.items():
            if key in ("id", "type", "display_name"):
                continue
            if key in SECRET_OPTION_KEYS:
                if str(value or "").strip():
                    secret_options.append(key)
                continue
            public_options[key] = value

        public_providers.append(
            {
                "id": pid,
                "type": ptype,
                "display_name": display_name,
                "options": public_options,
                "secret_options": secret_options,
                "has_management_key": "management_key" in secret_options,
            }
        )

    return {
        "config_path": str(config_path or CONFIG_PATH),
        "refresh_seconds": config.refresh_seconds,
        "providers": public_providers,
        "catalog": get_provider_catalog(),
    }


def _toml_quote_str(value: str) -> str:
    out = ['"']
    for ch in value:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\f":
            out.append("\\f")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _toml_key(key: str) -> str:
    return key if _BARE_TOML_KEY_RE.match(key) else _toml_quote_str(key)


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Non-finite float cannot be serialized to TOML: {value!r}")
        return repr(value)
    if isinstance(value, str):
        return _toml_quote_str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        items = ", ".join(f"{_toml_key(str(k))} = {_toml_value(v)}" for k, v in value.items())
        return "{ " + items + " }"
    raise TypeError(f"Unsupported TOML value type: {type(value).__name__}")


def serialize_config(config: Config) -> str:
    """Serialize ``Config`` into valid, deterministic TOML (stdlib only)."""
    lines = [
        "# ai-usage-indicator configuration",
        "# Managed by `ai-usage-indicator plans` or edited directly.",
        f"refresh_seconds = {int(config.refresh_seconds)}",
    ]
    if config.auto_refresh:
        lines.append("auto_refresh = true")

    for entry in config.providers:
        lines.append("")
        lines.append("[[providers]]")
        ordered_keys: list[str] = []
        for primary in ("id", "type", "display_name"):
            if primary in entry and entry[primary] is not None:
                ordered_keys.append(primary)
        for key in entry:
            if key not in ordered_keys and entry[key] is not None:
                ordered_keys.append(key)
        for key in ordered_keys:
            lines.append(f"{_toml_key(str(key))} = {_toml_value(entry[key])}")

    return "\n".join(lines) + "\n"


def save_config(config: Config, path: Path | None = None) -> Path:
    """Atomically persist ``config`` as TOML with restrictive ``0600`` permissions."""
    target = path or CONFIG_PATH
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        target.parent.chmod(0o700)
    except OSError:
        pass
    text = serialize_config(config)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.chmod(tmp, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target


def ensure_default_config() -> None:
    """Create the config dir + default file if missing, with restrictive perms."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not CONFIG_PATH.exists():
        CONFIG_PATH.write_text(DEFAULT_CONFIG_TOML)
        CONFIG_PATH.chmod(0o600)


def load_config(*, create: bool = True) -> Config:
    """Load configuration.

    ``create=False`` is used by the reusable telemetry API and JSON command, ensuring a
    read-only observation cannot create configuration as a side effect.
    """
    if create:
        ensure_default_config()
    if CONFIG_PATH.exists():
        with CONFIG_PATH.open("rb") as fh:
            data = tomllib.load(fh)
    else:
        data = tomllib.loads(DEFAULT_CONFIG_TOML)
    return Config(
        refresh_seconds=int(data.get("refresh_seconds", DEFAULT_REFRESH_SECONDS)),
        providers=list(data.get("providers", [])),
        auto_refresh=bool(data.get("auto_refresh", False)),
    )

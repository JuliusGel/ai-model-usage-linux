"""Claude plan-usage provider.

Reads the OAuth access token that Claude Code already stores locally and calls the same
account usage endpoint the official client uses. Credentials are never modified; Claude
Code remains responsible for refresh and re-authentication.

The endpoint is rate limited per token, and the budget is shared with every other reader
of that token (Claude Code itself polls it). A second request within roughly a minute of
any other gets ``429`` with a useless ``Retry-After: 0``. So the last good payload is kept
on disk: a very recent one is reused instead of calling again, and on a 429 it is replayed
as stale rather than turning the row into an error.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from ai_usage_indicator.net import HttpError, get_json
from ai_usage_indicator.providers.base import Provider, ProviderError
from ai_usage_indicator.telemetry import Confidence, Source, Telemetry
from ai_usage_indicator.telemetry_parsers import snapshot_from_claude_usage

DEFAULT_CREDENTIALS = Path.home() / ".claude" / ".credentials.json"
USAGE_URL = "https://api.anthropic.com/api/oauth/usage"

#: Reuse a payload younger than this instead of calling again (service + `plans` refresh
#: + `--once` can otherwise hit the endpoint seconds apart).
MIN_FETCH_GAP_SECONDS = 60.0
#: On a 429, replay the last good payload if it is no older than this.
MAX_STALE_SECONDS = 30 * 60.0


def _cache_dir() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "ai-usage-indicator"


class ClaudeProvider(Provider):
    id = "claude"
    display_name = "Claude"

    def __init__(self, provider_id: str = "claude", config: dict | None = None) -> None:
        super().__init__(config)
        self.id = provider_id
        self.display_name = self.config.get("display_name", "Claude")
        self._cred_path = Path(self.config.get("credentials_path", DEFAULT_CREDENTIALS))
        self._token: str | None = None
        self._expires_at: float = 0.0
        self._cache_path = _cache_dir() / f"claude-usage-{self.id}.json"

    def _read_cache(self) -> tuple[float, dict] | None:
        """Return ``(fetched_at, payload)`` from the last successful call, if usable."""
        try:
            cached = json.loads(self._cache_path.read_text(encoding="utf-8"))
            fetched_at = float(cached["fetched_at"])
            payload = cached["payload"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if not isinstance(payload, dict) or fetched_at > time.time():
            return None
        return fetched_at, payload

    def _write_cache(self, payload: dict) -> None:
        try:
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._cache_path.with_name(f".{self._cache_path.name}.{os.getpid()}.tmp")
            tmp.write_text(
                json.dumps({"fetched_at": time.time(), "payload": payload}), encoding="utf-8"
            )
            tmp.replace(self._cache_path)
        except OSError:
            pass  # the cache is an optimisation; never fail a good fetch over it

    def _from_cache(self, fetched_at: float, payload: dict, confidence: Confidence) -> Telemetry:
        telemetry = snapshot_from_claude_usage(
            payload,
            observed_at=datetime.fromtimestamp(fetched_at, timezone.utc),
            source=Source.CACHE,
            provider=self.id,
        )
        telemetry.confidence = confidence
        return telemetry

    def authenticate(self) -> None:
        data = json.loads(self._cred_path.read_text())["claudeAiOauth"]
        self._token = data["accessToken"]
        self._expires_at = data.get("expiresAt", 0) / 1000.0

    def fetch_telemetry(self) -> Telemetry:
        # Re-read the file each cycle so a background `claude` token refresh is picked up.
        self.authenticate()
        if self._expires_at and self._expires_at < time.time():
            raise ProviderError("token expired — run `claude` to refresh")

        cached = self._read_cache()
        if cached and time.time() - cached[0] < MIN_FETCH_GAP_SECONDS:
            return self._from_cache(*cached, Confidence.AUTHORITATIVE)

        headers = {
            "Authorization": f"Bearer {self._token}",
            "anthropic-beta": "oauth-2025-04-20",
            "anthropic-version": "2023-06-01",
            "User-Agent": "ai-usage-indicator/0.1",
        }
        try:
            data = get_json(USAGE_URL, headers)
        except HttpError as exc:
            if exc.status == 401:
                raise ProviderError("unauthorized — run `claude` to re-auth") from exc
            if exc.status == 429:
                if cached and time.time() - cached[0] < MAX_STALE_SECONDS:
                    return self._from_cache(*cached, Confidence.STALE)
                raise ProviderError("rate limited by Anthropic — will retry") from exc
            raise ProviderError(f"HTTP {exc.status}") from exc

        telemetry = snapshot_from_claude_usage(
            data,
            observed_at=datetime.now(timezone.utc),
            provider=self.id,
        )
        self._write_cache(data)  # only after it parsed: never replay a bad payload
        return telemetry
